"""Browser language preferences and translations for the server-rendered UI."""

import json
from functools import partial
from pathlib import Path

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import escape


DEFAULT = "en"
LANGUAGES = {"en": "English", "zh-CN": "简体中文"}
COOKIE = "stockinsight_language"
CHINESE = json.loads(Path(__file__).with_name("templates").joinpath("zh-CN.json").read_text(encoding="utf-8"))


def language(request):
    value = request.cookies.get(COOKIE)
    return value if value in LANGUAGES else DEFAULT


def translate(locale, message, *values):
    text = CHINESE.get(message, message) if locale == "zh-CN" else message
    return escape(text).format(*values) if values else text


def context(request):
    locale = language(request)
    return {"locale": locale, "tr": partial(translate, locale)}


def templates(**options):
    engine = Jinja2Templates(context_processors=[context], **options)
    # Standalone report fragments have no HTTP request or language cookie.
    engine.env.globals.update(locale=DEFAULT, tr=partial(translate, DEFAULT))
    return engine


def mount(app, template_engine, fields, csrf, *, reader=False, secure=False):
    @app.get("/settings/language")
    def language_settings(request: Request):
        return template_engine.TemplateResponse(
            request=request,
            name="questions.html" if reader else "desk.html",
            context={"view": "language", "screen": "language", "csrf": csrf,
                     "reader": reader, "languages": LANGUAGES},
        )

    @app.post("/settings/language")
    async def save_language(request: Request):
        data = await fields(request)
        locale = data.get("language")
        if locale not in LANGUAGES:
            raise ValueError("Choose a supported interface language.")
        response = RedirectResponse("/settings/language", status_code=303)
        response.set_cookie(COOKIE, locale, max_age=365 * 24 * 60 * 60,
                            httponly=True, secure=secure, samesite="lax")
        return response
