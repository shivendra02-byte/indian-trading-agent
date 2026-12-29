"""Shared test fixtures for isolated, network-free behavior tests."""

from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from typing import Iterator
from urllib.parse import urlsplit


AUTH_LOGIN_PATH = "/api/auth/login"
AUTH_SECRET = "test-auth-secret-not-for-production"
AUTH_USERNAME = "test-user"
SESSION_COOKIE = "trading_agent_session"
CSRF_COOKIE = "trading_agent_csrf"
CSRF_HEADER = "X-CSRF-Token"


class IsolatedStateTestCase:
    """Mixin that gives each test a fresh SQLite database and home directory."""

    def setUp(self):  # noqa: N802 - unittest protocol
        self._old_env = {
            key: os.environ.get(key)
            for key in (
                "TRADINGAGENTS_HOME",
                "TRADINGAGENTS_DB_PATH",
                "TRADINGAGENTS_ENV",
                "TRADINGAGENTS_AUTH_MODE",
                "APP_ENV",
                "TRADINGAGENTS_AUTH_SECRET",
                "TRADINGAGENTS_AUTH_PASSWORD",
                "TRADINGAGENTS_AUTH_USERNAME",
                "TRADINGAGENTS_LOCAL_AUTH_SECRET",
                "FRONTEND_URL",
                "TRADINGAGENTS_FRONTEND_URL",
                "KITE_API_KEY",
                "KITE_API_SECRET",
                "KITE_ACCESS_TOKEN",
                "KITE_ACCESS_TOKEN_DATE",
                "CORS_ORIGINS",
                "TRADINGAGENTS_SCHEDULER",
                "TRADINGAGENTS_AI_PANEL",
                "TRADINGAGENTS_OPTION_DATA",
                "TRADINGAGENTS_BACKUP",
                "TRADINGAGENTS_RESEARCH",
            )
        }
        self.home = tempfile.TemporaryDirectory(prefix="tradingagents-test-home-")
        self.db_path = os.path.join(self.home.name, "trading_agent.db")
        os.environ["TRADINGAGENTS_HOME"] = self.home.name
        os.environ["TRADINGAGENTS_DB_PATH"] = self.db_path
        os.environ["TRADINGAGENTS_SCHEDULER"] = "off"
        os.environ["TRADINGAGENTS_AI_PANEL"] = "off"   # scans never call the AI in tests
        os.environ["TRADINGAGENTS_OPTION_DATA"] = "off"   # the scheduler never downloads option files in tests
        os.environ["TRADINGAGENTS_BACKUP"] = "off"   # the scheduler never writes backups in tests
        os.environ["TRADINGAGENTS_RESEARCH"] = "off"   # the scheduler never runs research strategies in tests
        os.environ.pop("KITE_API_KEY", None)
        os.environ.pop("KITE_API_SECRET", None)
        os.environ.pop("KITE_ACCESS_TOKEN", None)
        os.environ.pop("KITE_ACCESS_TOKEN_DATE", None)

        import backend.db as db

        self.db = db
        self._old_db_path = db.DB_PATH
        db.DB_PATH = self.db_path
        db.ensure_db()

    def tearDown(self):  # noqa: N802 - unittest protocol
        self.db.DB_PATH = self._old_db_path
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.home.cleanup()


def configure_local_auth_environment() -> None:
    """Configure the deliberately explicit local-only auth test mode."""

    os.environ["TRADINGAGENTS_ENV"] = "local"
    os.environ["TRADINGAGENTS_AUTH_SECRET"] = AUTH_SECRET
    os.environ["TRADINGAGENTS_AUTH_USERNAME"] = AUTH_USERNAME
    os.environ.pop("TRADINGAGENTS_AUTH_PASSWORD", None)
    os.environ.pop("TRADINGAGENTS_LOCAL_AUTH_SECRET", None)


def csrf_headers(client) -> dict[str, str]:
    token = client.cookies.get(CSRF_COOKIE)
    if not token:
        raise AssertionError(
            f"authenticated session did not issue the {CSRF_COOKIE!r} cookie"
        )
    frontend = os.getenv("FRONTEND_URL", "http://localhost:3000")
    parsed = urlsplit(frontend)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return {CSRF_HEADER: token, "Origin": origin}


def login(client):
    response = client.post(
        AUTH_LOGIN_PATH,
        json={"username": AUTH_USERNAME, "password": AUTH_SECRET},
    )
    if response.status_code >= 400:
        raise AssertionError(
            f"test auth login failed: {response.status_code} {response.text}"
        )
    return response


@contextmanager
def fresh_test_client() -> Iterator:
    """Create the application client after test auth configuration is present."""

    configure_local_auth_environment()
    os.environ.setdefault("TRADINGAGENTS_SCHEDULER", "off")
    from fastapi.testclient import TestClient
    from backend.app import app

    with TestClient(app) as client:
        yield client


class BeforeDec8:
    """7 Dec 2026: ORB (stocks in play), the RSI fades (200-day filter), first-half-hour momentum and
    the 52-week-high book went live, NIFTY option buying was retired and the AI budgets grew. Tests of
    the earlier behaviour run under the baseline rule set ``before_dec8`` (the live rules before it)."""
    def setUp(self):
        super().setUp()
        from backend.decision.config import available_rule_sets, use_config
        cm = use_config(available_rule_sets()["before_dec8"])
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)


class CashBooksLive:
    """14 Dec 2026: dip in a winner and low-vol momentum moved to shadow after batch #3. Tests of
    their live behaviour (AI review, rules-only approval) take them out of the shadow list."""
    def setUp(self):
        super().setUp()
        from backend.decision.config import get_config
        g = get_config().global_
        old = list(g.shadow_strategies)
        g.shadow_strategies = [s for s in old if s not in ("winner_dip", "lowvol_mom")]
        self.addCleanup(setattr, g, "shadow_strategies", old)


class AlertsOn:
    """11 Dec 2026: the alerts section (RSI divergence, chart patterns + their trades, exit warnings)
    was retired in the live YAML. Tests of those features switch them back on."""
    def setUp(self):
        super().setUp()
        from unittest import mock
        from backend.signals import chart_patterns, divergence, exit_warnings
        div, cp, tw = divergence.settings(), chart_patterns.settings(), exit_warnings._cfg()
        patches = [
            mock.patch.object(divergence, "settings", lambda: div.model_copy(update={"enabled": True})),
            mock.patch.object(chart_patterns, "settings", lambda: cp.model_copy(update={
                "enabled": True, "trades": cp.trades.model_copy(update={"enabled": True})})),
            mock.patch.object(exit_warnings, "_cfg", lambda: tw.model_copy(update={"enabled": True})),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)


class RelativeStrengthOff:
    """18 Dec 2026: 1H stock-futures pullbacks and breakouts need the stock to be among the strongest /
    weakest vs NIFTY. Scan tests of other rules, whose fake stocks are not ranked that way, switch it off."""
    def setUp(self):
        super().setUp()
        from unittest import mock
        from backend.signals import rel_strength
        real = rel_strength.settings
        p = mock.patch.object(rel_strength, "settings", lambda extra: {**real(extra), "enabled": False})
        p.start()
        self.addCleanup(p.stop)


class SweepOn:
    """23 Dec 2026: the liquidity sweep was retired on stock futures and MCX. Tests of it switch it back on."""
    def setUp(self):
        super().setUp()
        from backend.decision.config import get_config
        for name in ("stock_futures", "mcx"):
            block = get_config().instruments[name].model_extra["liquidity_sweep"]
            self.addCleanup(block.__setitem__, "enabled", block["enabled"])
            block["enabled"] = True


class LineUpBeforeDec21:
    """21 Dec 2026: only six books stay live (``global.live_only``); futures and MCX setups, the momentum
    book and the cash books went to shadow, and shadow ideas and near-miss alerts were switched off.
    Tests of that earlier live behaviour switch the line-up back for the test."""
    def setUp(self):
        super().setUp()
        from backend.decision.config import get_config
        cfg = get_config()
        g = cfg.global_
        saved = [(g.live_only, "enabled", g.live_only.enabled),
                 (g.ai_panel.shadow_ideas, "enabled", g.ai_panel.shadow_ideas.enabled),
                 (g.ai_panel.shadow_ideas, "setups", g.ai_panel.shadow_ideas.setups),
                 (g.ai_panel.shadow_ideas, "max_per_day", g.ai_panel.shadow_ideas.max_per_day),
                 (g.ai_panel.shadow_ideas, "max_per_scan", g.ai_panel.shadow_ideas.max_per_scan)]
        g.live_only.enabled = False
        g.ai_panel.shadow_ideas.enabled = True
        g.ai_panel.shadow_ideas.setups = []             # 24 Dec 2026: live only sends the triangle breakouts
        g.ai_panel.shadow_ideas.max_per_day, g.ai_panel.shadow_ideas.max_per_scan = 4, 1
        for name in ("stock_futures", "index_futures", "mcx"):
            near = getattr(cfg.instruments[name], "near_miss", None)
            if isinstance(near, dict):
                saved.append((near, "alert", near.get("alert")))
                near["alert"] = True
        for obj, key, value in saved:
            if isinstance(obj, dict):
                self.addCleanup(obj.__setitem__, key, value)
            else:
                self.addCleanup(setattr, obj, key, value)


class RetiredDec22On:
    """22 Dec 2026: cash swing, low-vol momentum, first-half-hour momentum, the stock-futures RSI fade,
    the old NIFTY option books (opt_vwap_ema, opt_supertrend) and the shadow spread books 2h / v3 were
    retired. Tests of those books switch them back on for the test (config and backtest segments)."""
    def setUp(self):
        super().setUp()
        from unittest import mock
        from backend.backtest import batch, engine
        from backend.decision.config import get_config
        cfg = get_config()
        saved = []

        def put(obj, key, value):
            if isinstance(obj, dict):
                saved.append((obj, key, obj.get(key), key in obj))
                obj[key] = value
            else:
                saved.append((obj, key, getattr(obj, key), True))
                setattr(obj, key, value)
        for name in ("cash_swing", "lowvol_mom", "fhm"):
            put(cfg.instruments[name], "enabled", True)
        rsi = (cfg.instruments["stock_futures"].model_extra or {}).get("rsi_extreme")
        if isinstance(rsi, dict):
            put(rsi, "enabled", True)
        opt = cfg.instruments["nifty_options"].model_extra
        put(opt, "setups", ["opt_vwap_ema", "opt_supertrend"])
        spreads = cfg.instruments["option_spreads"].model_extra
        put(spreads["v2"], "variants", ["2h", "2h_daily"])
        put(spreads["v3"], "enabled", True)
        for obj, key, value, existed in saved:
            if not isinstance(obj, dict):
                self.addCleanup(setattr, obj, key, value)
            elif existed:
                self.addCleanup(obj.__setitem__, key, value)
            else:
                self.addCleanup(obj.pop, key, None)
        back = ("cash_swing", "lowvol_mom", "fhm_proxy", "rsi_fade_proxy")
        jobs = [("lowvol_mom", "Low-vol momentum portfolio (monthly, cash, retired)"),
                ("cash_swing", "Cash swing (daily, cash, retired)"),
                ("fhm_proxy", "First-half-hour momentum (retired)"),
                ("rsi_fade_proxy", "RSI fade, stock futures (retired)")]
        for p in (mock.patch.object(engine, "SEGMENTS", engine.SEGMENTS + back),
                  mock.patch.object(engine, "RETIRED_SEGMENTS",
                                    tuple(s for s in engine.RETIRED_SEGMENTS if s not in back)),
                  mock.patch.object(batch, "RULE_JOBS", batch.RULE_JOBS + jobs),
                  mock.patch.object(batch, "JOBS", batch.RULE_JOBS + jobs + batch.OTHER_JOBS),
                  mock.patch.object(batch, "LABELS", dict(batch.RULE_JOBS + jobs + batch.OTHER_JOBS)),
                  mock.patch.object(batch, "RETIRED", batch.RETIRED - set(back))):
            p.start()
            self.addCleanup(p.stop)


class DroppedDec28On:
    """28 Dec 2026: triangles and the 1H stock-futures pullback / breakout / range setups are no longer scanned.
    Tests of how they work switch them back on."""
    def setUp(self):
        super().setUp()
        from unittest import mock
        from backend.decision.config import get_config
        cfg = get_config()
        tri, ideas = cfg.instruments["triangle"], cfg.global_.ai_panel.shadow_ideas
        for p in (mock.patch.dict(cfg.instruments["stock_futures"].model_extra, {"tracking_off": []}),
                  mock.patch.object(tri, "enabled", True), mock.patch.object(ideas, "enabled", True)):
            p.start()
            self.addCleanup(p.stop)


class DipOn:
    """29 Dec 2026: dip in a winner is retired. Tests of how it works switch it back on (config, backtest menu, batch)."""
    def setUp(self):
        super().setUp()
        from unittest import mock
        from backend.backtest import batch, engine
        from backend.decision.config import get_config
        jobs = [("winner_dip", "Dip in a winner (daily, cash, retired)")]
        for p in (mock.patch.object(get_config().instruments["winner_dip"], "enabled", True),
                  mock.patch.object(engine, "SEGMENTS", ("winner_dip",) + engine.SEGMENTS),
                  mock.patch.object(engine, "RETIRED_SEGMENTS", tuple(s for s in engine.RETIRED_SEGMENTS if s != "winner_dip")),
                  mock.patch.object(batch, "RULE_JOBS", jobs + batch.RULE_JOBS),
                  mock.patch.object(batch, "JOBS", jobs + batch.JOBS)):
            p.start()
            self.addCleanup(p.stop)


class OffDec29On:
    """29 Dec 2026: trend pullback, range reversal, wide pullback and sector leaders are switched off. Tests of how they
    work switch them back on (config and backtest menu)."""
    def setUp(self):
        super().setUp()
        from unittest import mock
        from backend.backtest import engine
        from backend.decision.config import get_config
        books = get_config().instruments
        patches = [mock.patch.dict(books[b].model_extra, {"tracking_off": []}) for b in ("index_futures", "mcx")]
        patches += [mock.patch.dict(books[b].model_extra["trend_pullback"], {"enabled": True})
                    for b in ("stock_futures", "index_futures", "mcx")]
        patches += [mock.patch.object(books["sector_leaders"], "enabled", True),
                    mock.patch.object(engine, "SEGMENTS", (*engine.SEGMENTS, "sector_leaders")),
                    mock.patch.object(engine, "RETIRED_SEGMENTS", tuple(s for s in engine.RETIRED_SEGMENTS if s != "sector_leaders"))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
