-- An unchanged pair of closes can acquire a rank when a sparse market file is completed.
DROP INDEX one_close;
CREATE UNIQUE INDEX one_close ON session_prices(instrument_id,trading_day,binding,
    json_extract(data,'$.status'),
    CASE WHEN json_extract(data,'$.status')='ready' THEN coalesce(json_extract(data,'$.limited'),0) ELSE 0 END);
