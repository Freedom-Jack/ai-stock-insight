"""Optional local English event screening. Similarity allocates review, never a notification."""

import hashlib
import math
from pathlib import Path

from . import agent_tasks, config, preferences
from .db import now, write


MODEL = "all-MiniLM-L6-v2"
VERSION = MODEL + "/2"
REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
FILES = {
    "tokenizer.json": (466247, "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037"),
    "model_quint8_avx2.onnx": (23046789, "b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21"),
}
TOPICS = {
    "policy": "The government made a decision about economic policy, taxation, public spending or regulation.",
    "trade": "The story is about international trade, tariffs, export controls or industrial policy.",
    "geopolitics": "This is about armed conflict, diplomacy, energy security or geopolitical risks.",
    "macro": "This is about inflation, employment, economic data, central banks or interest rates.",
    "markets": "This is about stock markets, banks, credit, financial stability or asset prices.",
    "corporate": "This is about a business development such as earnings, acquisitions, sales or corporate governance.",
    "industry": "This is about technology investment, semiconductors, manufacturing or industrial supply chains.",
}
CONTRAST = (
    "This is a personal story, lifestyle tips or an advertisement.",
    "This is about celebrities, entertainment or sports.",
    "This is about a local crime, accident or a human tragedy.",
)
HOURLY_CAP = 12


def _verified(directory, name):
    size, digest = FILES[name]
    with config.local_path(directory / name).open("rb") as handle:
        raw = handle.read(size+1)
    if len(raw)!=size or hashlib.sha256(raw).hexdigest()!=digest:
        raise ValueError("Unexpected local screening model. Check the pinned revision and file hashes.")
    return raw


def install(folder, source):
    """Copy only a verified tokenizer and ONNX graph. Never fetch or execute repository code."""
    data = {name:_verified(Path(source),name) for name in FILES}
    dest = config.ensure_workspace(folder) / "models" / MODEL
    config.local_path(dest).mkdir(parents=True,exist_ok=True)
    for name, raw in data.items():
        path = dest / name
        if path.exists():
            _verified(dest,name)
        else:
            with path.open("xb") as handle:
                handle.write(raw)
    return VERSION


class Encoder:
    def __init__(self, directory):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.np = np
        self.tokenizer = Tokenizer.from_str(_verified(directory,"tokenizer.json").decode())
        self.tokenizer.enable_padding()
        self.tokenizer.enable_truncation(max_length=160)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning","0")
        self.session = ort.InferenceSession(_verified(directory,"model_quint8_avx2.onnx"),
                                            sess_options=options,providers=["CPUExecutionProvider"])
        self.axes = self.encode([*TOPICS.values(),*CONTRAST])

    def encode(self, texts):
        np = self.np
        tokens = self.tokenizer.encode_batch(texts)
        inputs = {key:np.asarray([getattr(row,field) for row in tokens],dtype=np.int64)
                  for key,field in (("input_ids","ids"),("token_type_ids","type_ids"),("attention_mask","attention_mask"))}
        features = self.session.run(None,inputs)[0]
        mask = inputs["attention_mask"][:,:,None]
        vec = (features*mask).sum(axis=1)/mask.sum(axis=1)
        return vec/np.maximum(np.linalg.norm(vec,axis=1,keepdims=True),1e-8)

    def __call__(self, title, summary):
        text = title if title==summary else title+". "+summary
        return (self.encode([text[:630]]) @ self.axes.T)[0].tolist()


def classify(values):
    if len(values)!=len(TOPICS)+len(CONTRAST) or not all(math.isfinite(v) and abs(v)<=1.0001 for v in values):
        raise ValueError("Invalid screening scores.")
    pos = max(values[:len(TOPICS)])
    neg = max(0,*values[len(TOPICS):])
    score = pos - .5*neg
    topic = list(TOPICS)[values.index(pos)]
    if pos>=.20 and score>=.19:
        return "candidate",topic,score
    if neg>pos+.04 and score<.08:
        return "low",topic,score
    return "uncertain",topic,score


def _capacity(db,stamp):
    start = agent_tasks.shift(stamp,-3600)
    used = db.execute("""SELECT (SELECT count(*) FROM news_checks WHERE checked_at>? AND outcome='added')+
          (SELECT count(*) FROM event_versions e JOIN agent_tasks t ON e.task_id=t.id
             WHERE e.admission_reason='second_pass' AND t.created_at>?)""",(start,start)).fetchone()[0]
    return max(0,HOURLY_CAP-used)


def second_pass(db,stamp):
    """An idle Worker can check uncertain stories. Keep the model verdict and the original timing."""
    if (agent_tasks.remaining(db,"public","batch",stamp)<=max(1,agent_tasks.batch_budget()//2)
            or not db.execute("""SELECT 1 FROM subscriptions WHERE name='agent.requested'
                    AND destination<>'' AND expires>?""",(stamp,)).fetchone()
            or db.execute("""SELECT 1 FROM agent_tasks t WHERE t.scope='public' AND t.lane='batch'
                    AND (t.state IN ('ready','leased') OR (t.created_at>? AND EXISTS
                        (SELECT 1 FROM event_versions e WHERE e.task_id=t.id AND e.admission_reason='second_pass')))
                    LIMIT 1""",(agent_tasks.shift(stamp,-900),)).fetchone()):
        return []
    candidates = db.execute("""SELECT e.event_id,e.version,n.model FROM news_checks n
        JOIN event_versions e USING(event_id,version)
        WHERE e.lane='archive' AND e.task_id IS NULL AND e.report IS NULL AND e.recovery IS NULL
          AND e.kind='news' AND e.admission_reason='outside_scope' AND n.prior_reason='outside_scope'
          AND (n.outcome='uncertain' OR (n.model=? AND n.outcome='retained' AND n.score>=0.08))
          AND e.received_at BETWEEN ? AND ? AND (e.published_at IS NULL OR e.published_at BETWEEN ? AND ?)
          AND NOT EXISTS (SELECT 1 FROM event_versions v WHERE v.event_id=e.event_id AND v.version>e.version)
          AND EXISTS (SELECT 1 FROM feed_state f WHERE f.source_id=e.source_id AND f.active)
        ORDER BY n.score DESC,e.received_at DESC LIMIT 3""",
        (MODEL+"/1",agent_tasks.shift(stamp,-1800),agent_tasks.shift(stamp,-300),
         agent_tasks.shift(stamp,-7200),stamp)).fetchall()
    if not candidates:
        return []
    selected = candidates[:_capacity(db,stamp)]
    db.executemany("""UPDATE event_versions SET lane='batch',admission_reason='second_pass'
                   WHERE event_id=? AND version=?""",[r[:2] for r in selected])
    return selected


def step(db, classify_text, *, at=None):
    """Read and encode outside the writer lock. Never replace a lease, a decision, or a symbol match."""
    stamp = at or now()
    row = db.execute("""SELECT e.* FROM event_versions e
        WHERE e.kind='news' AND e.task_id IS NULL AND e.report IS NULL AND e.recovery IS NULL
        AND e.admission_reason IN ('focus_topic','outside_scope') AND e.received_at BETWEEN ? AND ?
        AND e.source_id IN ('bbc_world','bbc_technology','cnbc')
        AND NOT EXISTS (SELECT 1 FROM news_checks n WHERE n.event_id=e.event_id AND n.version=e.version)
        ORDER BY e.received_at DESC,e.rowid DESC LIMIT 1""",(agent_tasks.shift(stamp,-86400),stamp)).fetchone()
    if not row:
        return False
    verdict, topic, score = classify(classify_text(row["title"],row["summary"]))
    stamp = at or now()
    with write(db):
        prior = row["admission_reason"]
        lane,reason,outcome = row["lane"],prior,"retained"
        if row["received_at"]<agent_tasks.shift(stamp,-6900):
            # The original deadline is already past. Flag misses for review,
            # never turn an old version into a new realtime task.
            outcome = "flagged" if prior=="outside_scope" and verdict=="candidate" else "historical"
        elif prior=="outside_scope" and verdict=="candidate":
            if _capacity(db,stamp) and agent_tasks.batch_budget():
                lane,reason,outcome = "batch","semantic_scope","added"
            else:
                outcome = "capacity"
        elif prior=="outside_scope":
            outcome = "uncertain" if verdict=="uncertain" else "low"
        elif prior=="focus_topic" and verdict=="low":
            profile = preferences.profile(db)
            if (profile["topics"]==preferences.Profile().topics and not profile["risks"]
                    and not profile["priority_symbols"]):
                lane,reason,outcome = "archive","semantic_low","quiet"
        args = (row["event_id"],row["version"])
        if not db.execute("""UPDATE event_versions SET lane=?,admission_reason=? WHERE event_id=? AND version=?
                AND task_id IS NULL AND report IS NULL AND admission_reason=? AND NOT EXISTS
                (SELECT 1 FROM news_checks WHERE event_id=? AND version=?)""",
                (lane,reason,*args,prior,*args)).rowcount:
            return True
        db.execute("INSERT INTO news_checks VALUES(?,?,?,?,?,?,?,?,?)",
                   (*args,stamp,VERSION,row["lane"],prior,outcome,topic,score))
        if lane=="batch" and outcome!="historical":
            # A feed may change only a teaser several times during the queue's five-minute wait.
            db.execute("""UPDATE event_versions SET lane='archive',admission_reason='newer_news_version'
                WHERE event_id=? AND version<(SELECT max(version) FROM event_versions WHERE event_id=?
                AND lane='batch' AND task_id IS NULL) AND lane='batch' AND task_id IS NULL AND kind='news'
                AND admission_reason IN ('focus_topic','semantic_scope') AND recovery IS NULL""",(args[0],args[0]))
    return True


def _state(db, state):
    with write(db):
        db.execute("INSERT OR REPLACE INTO news_engine VALUES(1,?,?,?)",(VERSION,state,now()))


def run(db, directory, stop):
    if not directory.is_dir():
        _state(db,"disabled")
        return
    while not stop.is_set():
        try:
            encoder = Encoder(directory)
            _state(db,"ready")
            seen = now()
            while not stop.is_set():
                if seen<agent_tasks.shift(now(),-60):
                    _state(db,"ready")
                    seen = now()
                stop.wait(.1 if step(db,encoder) else 3)
        except Exception:
            # Optional native runtime and model errors must not block public intake.
            _state(db,"unavailable")
            stop.wait(300)


def summary(db,stamp):
    engine = db.execute("SELECT model,state,updated_at FROM news_engine").fetchone()
    result = dict(engine) if engine else {"state":"disabled"}
    if result["state"]=="ready" and result["updated_at"]<agent_tasks.shift(stamp,-180):
        result["state"]="stale"
    result["counts_24h"] = dict(db.execute("""SELECT outcome,count(*) FROM news_checks
                         WHERE checked_at BETWEEN ? AND ? GROUP BY outcome""",(agent_tasks.shift(stamp,-86400),stamp)))
    result["second_pass_24h"] = dict(db.execute("""SELECT count(*) AS selected,
            count(*) FILTER (WHERE tier=3) AS silent,count(*) FILTER (WHERE tier IN (1,2)) AS visible
        FROM event_versions WHERE admission_reason='second_pass' AND received_at BETWEEN ? AND ?""",
            (agent_tasks.shift(stamp,-86400),stamp)).fetchone())
    return result


def audit(db, stamp):
    """Show overlapping revisions once. Keep publication and first observation separate."""
    return [dict(r) for r in db.execute("""SELECT e.event_id,e.version,e.title,e.source_id,e.published_at,
            e.received_at,e.admission_reason,n.topic,n.outcome,t.state AS task_state
        FROM event_versions e LEFT JOIN news_checks n USING(event_id,version)
        LEFT JOIN agent_tasks t ON t.id=e.task_id
        WHERE e.received_at BETWEEN ? AND ? AND e.kind='news' AND e.report IS NULL
          AND (n.outcome IN ('capacity','flagged','quiet','uncertain','low') OR t.state='expired')
          AND NOT EXISTS(SELECT 1 FROM event_versions v WHERE v.event_id=e.event_id
                         AND v.version>e.version AND v.received_at<=?)
        ORDER BY (n.outcome='quiet') ASC,e.received_at DESC LIMIT 12""",(agent_tasks.shift(stamp,-86400),stamp,stamp))]
