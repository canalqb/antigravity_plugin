"""Interface de linha de comando do Antigravity plugin canalqb."""
from __future__ import annotations

import argparse
import json
import os
import sys
import webbrowser

from . import claude_integration, db, modules, notifications, opencode_integration, paths, probe_support, providers, proxy_manager, routing, server, startup, updater


def _out(obj, as_json: bool) -> None:
    if as_json:
        print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))
    else:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, (dict, list)):
                    print("%s: %s" % (k, json.dumps(v, ensure_ascii=False)))
                else:
                    print("%s: %s" % (k, v))
        else:
            print(obj)


def cmd_init(args) -> int:
    db.init_db()
    try:
        providers.ensure_fresh_antigravity_defaults()
    except Exception:
        pass
    if args.addon_path:
        db.set_setting("addon_path", os.path.abspath(args.addon_path), "init")
    if args.addon_data_dir:
        db.set_setting("addon_data_dir", os.path.abspath(args.addon_data_dir), "init")
    if args.web_port:
        db.set_setting("web_port", str(int(args.web_port)), "init")
    if args.port:
        ok, msg = proxy_manager.validate_port(args.port, allow_same=True)
        if not ok:
            print(msg, file=sys.stderr)
            return 2
        db.set_setting("access_port", str(int(args.port)), "init")
    if args.startup in ("on", "off"):
        startup.set_startup(args.startup == "on", origin="init")
    result = {"ok": True, "port": proxy_manager.get_port(), "addon_path": str(proxy_manager._addon_path()),
              "data_dir": str(paths.data_dir())}
    if not args.no_migrate:
        result["migration"] = proxy_manager.initialize("init")
    if not args.skip_addon_write:
        result["addon_write"] = proxy_manager.write_addon_models()
    _out(result, args.json)
    return 0


def cmd_update(args) -> int:
    if args.mark_current:
        res = updater.mark_current()
    elif getattr(args, "state", False):
        res = updater.state()
    elif getattr(args, "clear_pending", False):
        res = updater.clear_pending_restart()
    elif getattr(args, "mark_notified", None):
        res = updater.mark_notified(args.mark_notified)
    elif args.check:
        res = updater.check_update()
    else:
        res = updater.apply_update(progress_file=args.progress_file or None, force=bool(args.force))
    _out(res, args.json)
    if res.get("busy"):
        return 0
    return 0 if res.get("ok") else 1


def cmd_status(args) -> int:
    snap = proxy_manager.status_snapshot()
    if args.json:
        print(json.dumps(snap, ensure_ascii=False, default=str))
    else:
        print("%s v%s" % (snap["product"], snap["version"]))
        print("Porta: %s | Servico: %s" % (snap["port"], snap["service"].get("status", "?")))
        print("Modelos: %s (ativos %s) | Provedores: %s | Credenciais: %s" % (
            snap["counts"]["models"], snap["counts"]["models_active"],
            snap["counts"]["providers"], snap["counts"]["credentials"]))
        print("Nao lidas: %s | Modelo preferido: %s" % (snap["counts"]["notifications_unread"], snap["preferred_model"] or "-"))
    return 0


def cmd_service(args) -> int:
    action = args.action
    if action == "start":
        res = proxy_manager.start_service()
    elif action == "stop":
        res = proxy_manager.stop_service()
    elif action == "restart":
        res = proxy_manager.restart_service()
    else:
        res = proxy_manager.service_status()
    _out(res, args.json)
    if action in ("start", "stop", "restart"):
        return 0 if res.get("ok") else 1
    return 0


def cmd_set_port(args) -> int:
    res = proxy_manager.set_port(int(args.port), origin="cli")
    _out(res, args.json)
    return 0 if res.get("ok") else 1


def cmd_sync(args) -> int:
    if args.provider:
        res = providers.sync_provider(args.provider, origin="cli")
        res["addon_write"] = proxy_manager.write_addon_models()
    else:
        res = providers.sync_all(origin="cli")
    _out(res, args.json)
    return 0


def cmd_notifications(args) -> int:
    if args.mark_shown is not None:
        notifications.mark_shown(int(args.mark_shown))
    if args.read_all:
        notifications.mark_read(None, True)
    elif args.read is not None:
        notifications.mark_read(int(args.read), False)
    items = notifications.list_notifications(unread_only=args.unread, limit=int(args.limit))
    if args.json:
        print(json.dumps(items, ensure_ascii=False, default=str))
    else:
        for n in items:
            print("[%s] #%s %s — %s" % (n.get("severity"), n.get("id"), n.get("title"), n.get("message_safe")))
    return 0


def cmd_startup(args) -> int:
    action = args.action or "status"
    if action == "on":
        res = startup.set_startup(True, origin="cli")
    elif action == "off":
        res = startup.set_startup(False, origin="cli")
    else:
        res = {"enabled": startup.is_startup_enabled(), "command": startup.startup_command()}
    _out(res, args.json)
    return 0


def cmd_about(args) -> int:
    info = {
        "product": paths.PRODUCT_NAME, "version": paths.version(), "publisher": paths.PUBLISHER,
        "domain": paths.DOMAIN, "app_root": str(paths.app_root()),
        "install_dir": str(paths.default_install_dir()), "data_dir": str(paths.data_dir()),
        "logs_dir": str(paths.logs_dir()), "addon_path": str(proxy_manager._addon_path()),
        "addon_data_dir": str(proxy_manager._addon_data_dir()),
    }
    _out(info, args.json)
    return 0


def cmd_install_modules(args) -> int:
    res = modules.install_enabled_modules()
    _out(res, args.json if hasattr(args, "json") else False)
    return 0 if res.get("ok") else 2


def cmd_test_modules(args) -> int:
    res = modules.test_enabled_modules()
    _out(res, args.json if hasattr(args, "json") else False)
    return 0 if res.get("ok") else 2


def cmd_sync_agents(args) -> int:
    from . import agent_tools
    ws = getattr(args, "workspace", None) or None
    _out(agent_tools.sync_mcp_to_agents(workspace_dir=ws), args.json if hasattr(args, "json") else False)
    return 0


def cmd_set_module_token(args) -> int:
    _out(modules.save_module_token(args.module, args.env, args.value), args.json if hasattr(args, "json") else False)
    return 0


def cmd_serve(args) -> int:
    server.serve_forever(port=args.port or proxy_manager.get_web_port())
    return 0


def cmd_ensure_server(args) -> int:
    url = server.ensure_server()
    print(url)
    if args.open:
        target = "https://antigravity.canalqb.com.br/"
        try:
            cand = (db.get_setting("site_url", target) or "").strip()
            low = cand.lower()
            if cand.startswith(("http://", "https://")) and "127.0.0.1" not in low and "localhost" not in low:
                target = cand
        except Exception:
            pass
        webbrowser.open(target)
    return 0


def cmd_probe(args) -> int:
    _out(probe_support.probe_hardware(), args.json if hasattr(args, "json") else False)
    return 0


def cmd_validate(args) -> int:
    _out(providers.validate_credential(args.credential_id), args.json)
    return 0


def cmd_write_addon(args) -> int:
    _out(proxy_manager.write_addon_models(), args.json)
    return 0


def cmd_integrate_claude(args) -> int:
    res = claude_integration.integrate(validate=not args.no_validate, restart_app=not args.no_restart)
    _out(res, args.json)
    return 0 if res.get("ok") else 1


def cmd_register_claude_mcp(args) -> int:
    res = claude_integration.register_mcp(restart_app=not args.no_restart)
    _out(res, args.json)
    return 0 if res.get("ok") else 1


def cmd_smtp(args) -> int:
    from . import user_reports

    if args.clear:
        user_reports.clear_smtp_config()
        res = {"ok": True, "status": user_reports.smtp_status()}
        _out(res, args.json)
        if not args.json:
            print("Credenciais SMTP locais removidas.")
        return 0
    if args.status:
        res = user_reports.smtp_status()
        _out(res, args.json)
        if not args.json:
            print("SMTP configurado: %s (%s)" % ("sim" if res["configured"] else "nao", res["source"] or "sem credencial"))
        return 0
    import getpass

    user = input("E-mail Gmail remetente: ").strip()
    password = getpass.getpass("Senha de aplicativo do Gmail (nao sera exibida): ")
    res = user_reports.configure_smtp(user, password)
    out = {"ok": res["ok"], "status": user_reports.smtp_status()}
    if not res["ok"]:
        out["error"] = res["error"]
    _out(out, args.json)
    if not args.json:
        print("Credenciais salvas com protecao local." if res["ok"] else "Falha ao salvar credenciais: %s" % res["error"])
    return 0 if res["ok"] else 1


def cmd_auto_sync(args) -> int:
    from . import auto_sync

    if args.enable:
        auto_sync.set_enabled(True)
    elif args.disable:
        auto_sync.set_enabled(False)
    if args.interval is not None:
        auto_sync.set_interval(int(args.interval))
    if args.run_now:
        res = auto_sync.run_once(origin="manual")
        res["status"] = auto_sync.status()
    else:
        res = auto_sync.status()
    _out(res, args.json)
    return 0 if res.get("ok", True) else 1


def cmd_sync_opencode(args) -> int:
    db.init_db()
    res = opencode_integration.sync_from_antigravity(repair_only=bool(args.repair_only), origin="cli")
    _out(res, args.json)
    return 0 if res.get("ok") else 1


def cmd_opencode_status(args) -> int:
    db.init_db()
    _out(opencode_integration.state(), args.json)
    return 0


def cmd_sync_models_daemon(args) -> int:
    """Executa uma sincronizacao periodica em segundo plano (opcional)."""
    import time

    interval_min = max(15, int(db.get_setting("sync_interval", "360") or "360"))
    while True:
        try:
            providers.sync_all(origin="agendada")
            proxy_manager.write_addon_models()
        except Exception:
            pass
        time.sleep(interval_min * 60)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="antigravity_plugin", description=paths.PRODUCT_NAME)
    p.add_argument("--json", action="store_true", default=False)
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("init")
    s.add_argument("--port", type=int)
    s.add_argument("--web-port", type=int)
    s.add_argument("--addon-path")
    s.add_argument("--addon-data-dir")
    s.add_argument("--startup", choices=["on", "off"])
    s.add_argument("--no-migrate", action="store_true")
    s.add_argument("--skip-addon-write", action="store_true")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("status")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("service")
    s.add_argument("action", choices=["start", "stop", "restart", "status"])
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_service)

    s = sub.add_parser("set-port")
    s.add_argument("port", type=int)
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_set_port)

    s = sub.add_parser("sync")
    s.add_argument("--provider")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_sync)

    s = sub.add_parser("notifications")
    s.add_argument("--unread", action="store_true")
    s.add_argument("--limit", type=int, default=100)
    s.add_argument("--read", type=int)
    s.add_argument("--read-all", action="store_true")
    s.add_argument("--mark-shown", type=int)
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_notifications)

    s = sub.add_parser("startup")
    s.add_argument("action", nargs="?", choices=["on", "off", "status"], default="status")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_startup)

    s = sub.add_parser("about")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_about)

    s = sub.add_parser("install-modules")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_install_modules)

    s = sub.add_parser("test-modules")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_test_modules)

    s = sub.add_parser("sync-agents")
    s.add_argument("--workspace", default="", help="Pasta de projeto para gravar .agents/mcp_config.json e opencode.json[c]")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_sync_agents)

    s = sub.add_parser("set-module-token")
    s.add_argument("module")
    s.add_argument("env")
    s.add_argument("value")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_set_module_token)

    s = sub.add_parser("serve")
    s.add_argument("--port", type=int)
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("ensure-server")
    s.add_argument("--open", action="store_true")
    s.set_defaults(func=cmd_ensure_server)

    s = sub.add_parser("probe")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_probe)

    s = sub.add_parser("validate")
    s.add_argument("credential_id")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_validate)

    s = sub.add_parser("write-addon")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_write_addon)

    s = sub.add_parser("integrate-claude")
    s.add_argument("--no-validate", action="store_true", default=False)
    s.add_argument("--no-restart", action="store_true", default=False)
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_integrate_claude)

    s = sub.add_parser("register-claude-mcp")
    s.add_argument("--no-restart", action="store_true", default=False)
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_register_claude_mcp)

    s = sub.add_parser("auto-sync")
    s.add_argument("--status", action="store_true", default=False)
    s.add_argument("--enable", action="store_true", default=False)
    s.add_argument("--disable", action="store_true", default=False)
    s.add_argument("--interval", type=int, default=None, help="intervalo em minutos (minimo 15)")
    s.add_argument("--run-now", action="store_true", default=False)
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_auto_sync)

    s = sub.add_parser("sync-opencode")
    s.add_argument("--repair-only", action="store_true", default=False)
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_sync_opencode)

    s = sub.add_parser("opencode-status")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_opencode_status)

    s = sub.add_parser("smtp")
    s.add_argument("--status", action="store_true", default=False)
    s.add_argument("--clear", action="store_true", default=False)
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_smtp)

    s = sub.add_parser("update")
    s.add_argument("--check", action="store_true", default=False)
    s.add_argument("--mark-current", action="store_true", default=False)
    s.add_argument("--state", action="store_true", default=False)
    s.add_argument("--clear-pending", action="store_true", default=False)
    s.add_argument("--mark-notified", default="")
    s.add_argument("--force", action="store_true", default=False)
    s.add_argument("--progress-file", default="")
    s.add_argument("--json", action="store_true", default=False)
    s.set_defaults(func=cmd_update)

    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "cmd", None):
        parser.print_help()
        return 0
    try:
        db.init_db()
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc), "type": type(exc).__name__}, ensure_ascii=False))
        else:
            print("Erro: %s" % exc, file=sys.stderr)
        return 1
