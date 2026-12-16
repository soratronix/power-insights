"""Run the private preview without trusting proxy headers."""

import uvicorn

from .app import create_app


def main() -> None:
    try:
        app = create_app()
    except (ValueError, OSError) as exc:
        raise SystemExit(f'Power Insights could not start: {exc}') from None
    uvicorn.run(app, host='127.0.0.1', port=12000, proxy_headers=False,
                access_log=False, ws='none')


if __name__ == '__main__':
    main()
