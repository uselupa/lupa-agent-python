"""Runs a program with the Lupa agent, without changing its code:

    LUPA_SERVER=http://127.0.0.1:7400 LUPA_APP=orders LUPA_AGENT_KEY=... python -m lupa_agent app.py [arguments]
    ... python -m lupa_agent -m uvicorn main:app
"""
import runpy
import sys

import lupa_agent


def main():
    arguments = sys.argv[1:]
    if not arguments or arguments[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if arguments else 2
    import os
    from lupa_agent import probes
    # Processes this program starts fresh (workers, a reloader's child) find the agent through
    # PYTHONPATH: the boot folder holds a sitecustomize that starts it there too.
    package = os.path.dirname(os.path.abspath(lupa_agent.__file__))
    paths = [os.path.join(package, "boot"), os.path.dirname(package)] + [path for path in os.environ.get("PYTHONPATH", "").split(os.pathsep) if path]
    os.environ["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(paths))
    os.environ["LUPA_AUTOSTART"] = "1"
    if arguments[0] == "-m":
        if len(arguments) < 2:
            print("python -m lupa_agent -m <module> [arguments]", file=sys.stderr)
            return 2
        probes.main_is(arguments[1])
        lupa_agent.start(launched=True)
        sys.argv = arguments[1:]
        runpy.run_module(arguments[1], run_name="__main__", alter_sys=True)
    else:
        probes.main_is(os.path.splitext(os.path.basename(arguments[0]))[0])
        lupa_agent.start(launched=True)
        sys.argv = arguments
        sys.path.insert(0, os.path.dirname(os.path.abspath(arguments[0])))
        runpy.run_path(arguments[0], run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main())
