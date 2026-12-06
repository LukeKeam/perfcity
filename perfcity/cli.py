"""Command line entry point."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .app import Session, run_live, run_once
from .config import load, write_default_config
from .store import Store


def _defaults_to_serve(given: list[str]) -> bool:
    """Bare invocation (no arguments at all) serves the browser view.

    Any explicit argument keeps the historical behaviour, so flags and saved
    scripts never change meaning; ``--terminal`` asks for the glyph view
    outright.
    """
    return not given


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="perfcity",
        description="A persistent isometric terminal city built from real hardware activity.")
    p.add_argument("--version", action="version", version=f"perfcity {__version__}")
    p.add_argument("--terminal", action="store_true",
                   help="run the terminal city view instead of serving the browser")
    p.add_argument("--new-city", action="store_true",
                   help="abandon the current city and generate a new one from a fresh seed")
    p.add_argument("--seed", type=int, default=None, help="rebuild a specific city seed")
    p.add_argument("--width", type=int, default=0, help="override terminal width")
    p.add_argument("--height", type=int, default=0, help="override terminal height")
    p.add_argument("--fps", type=float, default=None, help="render rate")
    p.add_argument("--once", action="store_true", help="render one frame and exit")
    p.add_argument("--duration", type=float, default=0.0, metavar="SECONDS",
                   help="run the live loop for this long, then exit cleanly (0 = forever)")
    p.add_argument("--simulate-hours", type=float, default=0.0, metavar="H",
                   help="preview: fast-forward H hours of sampling (never saved)")
    p.add_argument("--html", metavar="FILE", help="write the frame as styled HTML")
    p.add_argument("--txt", metavar="FILE", help="write the frame as plain text")
    p.add_argument("--page", metavar="FILE",
                   help="write a self-contained browser page for the city")
    p.add_argument("--city", default=None, metavar="KEY",
                   help="city style: sydney | paris | newyork | london | tokyo | "
                        "rome | pisa | cairo | sanfrancisco | venice | rio | dubai")
    p.add_argument("--serve", nargs="?", const=-1, type=int, metavar="PORT",
                   help="serve the city in a browser (default port from PC_PORT/.env, else 9999)")
    p.add_argument("--bind", default=None, metavar="HOST",
                   help="interface to bind (--serve): 127.0.0.1 by default; "
                        "0.0.0.0 to view the city from another machine")
    p.add_argument("--stats", action="store_true", help="print city statistics and exit")
    p.add_argument("--write-config", action="store_true", help="write a default config.toml")
    return p


def main(argv: list[str] | None = None) -> int:
    given = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(given)
    cfg = load()
    from .city import growth as _growth

    _growth.configure(cfg.target_days)      # the ladder follows the configured target
    if args.fps is not None:
        cfg.fps = args.fps

    # Bare invocation serves the browser view — that is the one that looks
    # like a game. `--terminal` (or any other flag) keeps the old behaviour.
    if _defaults_to_serve(given) and not args.terminal:
        args.serve = -1

    if args.write_config:
        path = write_default_config(force=True)
        print(f"wrote {path}")
        return 0

    if args.stats:
        store = Store(cfg.db_path)
        try:
            stats = store.stats()
            for key, value in stats.items():
                print(f"{key:>14}: {value}")
            print("\ndevice growth:")
            for row in store.export_devices():
                print(f"  {row['kind']:8} {row['id']:44} dp={row['dp']:8.1f} "
                      f"h={row['hours']:7.1f}  {row['label'][:30]}")
        finally:
            store.close()
        return 0

    if args.page:
        from .webapp import snapshot

        hours = args.simulate_hours or 2160.0
        snapshot(args.page, args.seed or cfg.city_seed_hint(), hours, 33,
                 args.city or "generic")
        print(f"wrote {args.page} ({hours:.0f} simulated hours)")
        return 0

    if args.serve == -1:
        args.serve = int(getattr(cfg, "port", 9999))
    if args.serve is not None:
        from .webapp import serve

        from .city.plan import generate

        session = Session(cfg, args.seed)
        # The browser is not a character grid: rebuild the plan for the 17x17
        # pixel plane instead of whatever the terminal would fit.
        # The browser shows a window into the city, not the whole plane: a
        # 17-tile diamond leaves empty triangles in a 16:9 frame no matter how it
        # is zoomed, because a diamond cannot fill a rectangle.
        city_key = args.city or session.store.get_meta("city_style", "generic")
        session.plan = generate(session.seed, session.collector.devices, 33, city_key)
        session.collector.sample()
        session.tel = session.collector.sample()
        if args.simulate_hours:
            # Explore a mature city without touching the save: the ladder is
            # advanced in memory only, so a preview cannot become the real city.
            from .city import growth

            mean = (sum(session.tel.util.values()) / max(1, len(session.tel.util))
                    if session.tel.util else 0.4)
            for device in session.collector.devices:
                state = session.states[device.id]
                state.dp = growth.gain(state.dp, session.tel.util.get(device.id, mean),
                                       args.simulate_hours, session.plan.bias.get(device.id, 1.0))
                state.level = growth.level_of(state.dp)
        try:
            serve(session, host=args.bind or getattr(cfg, "bind", "127.0.0.1"),
                  port=args.serve)
        finally:
            session.close()
        return 0

    if args.once or args.simulate_hours or args.html or args.txt:
        text = run_once(cfg, simulate_hours=args.simulate_hours, dump_html=args.html,
                        dump_txt=args.txt, width=args.width, height=args.height,
                        new_seed=args.seed)
        if args.simulate_hours:
            print(f"# preview: {args.simulate_hours:.0f} simulated hours (not saved)",
                  file=sys.stderr)
        if not args.txt:
            print(text)
        return 0

    new_seed = None
    if args.new_city:
        import os

        new_seed = int.from_bytes(os.urandom(4), "big")
    elif args.seed is not None:
        new_seed = args.seed
    return run_live(cfg, new_seed, args.duration)


if __name__ == "__main__":
    raise SystemExit(main())
