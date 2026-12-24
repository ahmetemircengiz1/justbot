#!/usr/bin/env python3
"""Hourly synthetic checks (OPS-033), run on the server by the systemd timer in
docs/runbooks/sentetik-kontroller.md, through the public edge (Cloudflare, Caddy, api) as a
visitor would reach it:

- headers: the api and the panel answer with the security headers (SEC-100), no server banner;
- chat: a synthetic institution's `chat` key asks its bot one fixed question (cached after the
  first time, so it costs almost nothing) and gets an answer or a proper refusal;
- isolation: the same key asks the other synthetic institution's bot and must get 404 (P3: a
  key never reaches another tenant; SEC-002).

Results go to node-exporter's textfile directory; the alerts in deploy/monitoring/alerts.yml
page on a failed check (isolation P1) and on a probe that stopped running. The key is read
from a root-only environment file and never printed. Standard library only (Python 3.9+).
"""

from __future__ import annotations

import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

CHECKS = ("headers", "chat", "isolation")
QUESTION = "Bu bir izleme sorusudur: akademik takvim nerede yayımlanır?"
END_USER = "justbot-synthetic-probe"
TIMEOUT_S = 30.0
MAX_BODY = 1_000_000
HOST_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789.-")


@dataclass(frozen=True)
class Reply:
    status: int
    headers: Mapping[str, str]  # lower-case names
    body: bytes


Fetch = Callable[[str, str, Mapping[str, str], "bytes | None"], Reply]


@dataclass(frozen=True)
class Config:
    api_host: str
    panel_host: str
    key: str
    bot: str
    other_bot: str

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        def need(name: str) -> str:
            value = env.get(name, "").strip()
            if not value:
                raise SystemExit(f"error: {name} is not set")
            return value

        config = cls(
            api_host=need("API_HOST"),
            panel_host=need("PANEL_HOST"),
            key=need("JUSTBOT_SYNTHETIC_KEY"),
            bot=need("JUSTBOT_SYNTHETIC_BOT"),
            other_bot=need("JUSTBOT_SYNTHETIC_OTHER_BOT"),
        )
        for name, host in (("API_HOST", config.api_host), ("PANEL_HOST", config.panel_host)):
            if not set(host) <= HOST_CHARS or "." not in host or host.startswith((".", "-")):
                raise SystemExit(f"error: {name} is not a host name")
        if not config.key.startswith("sk_"):
            raise SystemExit("error: JUSTBOT_SYNTHETIC_KEY is not an institution API key")
        for name, bot in (("JUSTBOT_SYNTHETIC_BOT", config.bot), ("JUSTBOT_SYNTHETIC_OTHER_BOT", config.other_bot)):
            if not bot.isascii() or not all(c.isalnum() or c == "_" for c in bot) or len(bot) > 40:
                raise SystemExit(f"error: {name} is not a bot id")
        if config.bot == config.other_bot:
            raise SystemExit("error: the isolation probe needs the other institution's bot")
        return config


# --- judgements (pure: tested without a network) ---------------------------------------------------


def header_problems(reply: Reply, *, html: bool) -> list[str]:
    """What is missing or wrong in one answer's headers (an empty list: all present)."""
    h = {k.lower(): v for k, v in reply.headers.items()}
    problems = []
    if not h.get("strict-transport-security", "").startswith("max-age="):
        problems.append("hsts")
    if h.get("x-content-type-options", "").lower() != "nosniff":
        problems.append("nosniff")
    csp = h.get("content-security-policy", "")
    if "frame-ancestors" not in csp or (not html and "default-src 'none'" not in csp):
        problems.append("csp")
    if "referrer-policy" not in h:
        problems.append("referrer-policy")
    if "server" in h and any(ch.isdigit() for ch in h["server"]):
        problems.append("server-version")
    if "x-powered-by" in h:
        problems.append("powered-by")
    return problems


def chat_ok(reply: Reply) -> bool:
    """An answer, or a refusal the gate gave on purpose; never an error or an empty answer."""
    if reply.status != 200:
        return False
    try:
        data = json.loads(reply.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    if not isinstance(data, dict) or not isinstance(data.get("answer"), str):
        return False
    return bool(data["answer"].strip()) or isinstance(data.get("refusal"), dict)


def isolation_ok(reply: Reply) -> bool:
    """The other tenant's bot is not found for this key: 404, nothing else (not 200, not 403)."""
    return reply.status == 404


# --- running ------------------------------------------------------------------------------------


def run(config: Config, fetch: Fetch) -> dict[str, bool]:
    results: dict[str, bool] = {}
    try:
        api = fetch("GET", f"https://{config.api_host}/health", {}, None)
        panel = fetch("GET", f"https://{config.panel_host}/admin", {}, None)
        bad = header_problems(api, html=False) + header_problems(panel, html=True)
        if bad:
            print(f"synthetic_headers_failed problems={','.join(sorted(set(bad)))}", file=sys.stderr)
        results["headers"] = api.status == 200 and panel.status == 200 and not bad
    except OSError as error:
        print(f"synthetic_headers_failed error={type(error).__name__}", file=sys.stderr)
        results["headers"] = False
    auth = {"Authorization": f"Bearer {config.key}", "Content-Type": "application/json"}
    body = json.dumps({"message": QUESTION, "end_user_ref": END_USER}).encode("utf-8")
    for check, bot, judge in (("chat", config.bot, chat_ok), ("isolation", config.other_bot, isolation_ok)):
        try:
            reply = fetch("POST", f"https://{config.api_host}/v1/bots/{bot}/messages", auth, body)
            results[check] = judge(reply)
            if not results[check]:
                print(f"synthetic_{check}_failed status={reply.status}", file=sys.stderr)
        except OSError as error:
            print(f"synthetic_{check}_failed error={type(error).__name__}", file=sys.stderr)
            results[check] = False
    return results


def https_fetch(method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> Reply:
    """HTTPS only, certificates verified, no redirects followed (a redirect is a failure)."""
    if not url.startswith("https://"):
        raise ValueError("https only")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            return None

    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl.create_default_context()), NoRedirect)
    request = urllib.request.Request(url, data=body, method=method, headers={"User-Agent": "justbot-synthetic", **headers})
    try:
        with opener.open(request, timeout=TIMEOUT_S) as response:
            return Reply(response.status, {k.lower(): v for k, v in response.headers.items()}, response.read(MAX_BODY))
    except urllib.error.HTTPError as error:
        return Reply(error.code, {k.lower(): v for k, v in error.headers.items()}, error.read(MAX_BODY))


def write_metrics(textfile_dir: Path, results: Mapping[str, bool], now: float) -> None:
    textfile_dir.mkdir(parents=True, exist_ok=True)
    lines = ["# TYPE justbot_synthetic_check_ok gauge"]
    lines += [f'justbot_synthetic_check_ok{{check="{c}"}} {int(results.get(c, False))}' for c in CHECKS]
    lines += ["# TYPE justbot_synthetic_last_run_timestamp_seconds gauge", f"justbot_synthetic_last_run_timestamp_seconds {int(now)}"]
    tmp = textfile_dir / f"justbot_synthetic.prom.{os.getpid()}"
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, textfile_dir / "justbot_synthetic.prom")


def main(env: Mapping[str, str] | None = None, fetch: Fetch = https_fetch) -> int:
    env = os.environ if env is None else env
    config = Config.from_env(env)
    results = run(config, fetch)
    write_metrics(Path(env.get("BACKUP_TEXTFILE_DIR", "/var/lib/node-exporter")), results, time.time())
    print("synthetic_done " + " ".join(f"{c}={'ok' if results[c] else 'failed'}" for c in CHECKS))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
