"""Запуск сервера: python -m wave_radio_server (или python radio_server.py)."""
import argparse
import sys

from .config import DEFAULT_DB, VERSION, ServerConfig
from .server import create_server


def main(argv=None):
    ap = argparse.ArgumentParser(description="Сервер WaveRadio")
    ap.add_argument("--host", default="127.0.0.1",
                    help="адрес (по умолчанию только этот компьютер)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--invite", default="", help="код приглашения для регистрации")
    ap.add_argument("--no-register", action="store_true", help="закрыть регистрацию")
    ap.add_argument("--behind-proxy", action="store_true",
                    help="брать IP из X-Forwarded-For (за ngrok)")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--watch-stdin", action="store_true",
                    help="остановиться, когда клиент закроет канал (для автозапуска)")
    ap.add_argument("--version", action="version", version=f"WaveRadio Server {VERSION}")
    args = ap.parse_args(argv)

    cfg = ServerConfig(host=args.host, port=args.port, db=args.db,
                       invite=args.invite, no_register=args.no_register,
                       behind_proxy=args.behind_proxy, verbose=args.verbose,
                       watch_stdin=args.watch_stdin)
    print(f"WaveRadio Server {VERSION}")
    print(f"Адрес: http://{cfg.host}:{cfg.port}")
    print(f"База:  {cfg.db}")
    print("Регистрация:", "по приглашению" if cfg.invite
          else ("закрыта" if cfg.no_register else "открыта"))
    if cfg.host not in ("127.0.0.1", "localhost"):
        print("ВНИМАНИЕ: сервер доступен по сети. Для интернета лучше ngrok (https).")
    else:
        print("Для друзей: ngrok http", cfg.port, "и вставьте https-ссылку в приложение.")
    try:
        srv = create_server(cfg)
    except OSError as e:
        print(f"Не удалось занять порт {cfg.port}: {e}", file=sys.stderr)
        return 1
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлен.")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
