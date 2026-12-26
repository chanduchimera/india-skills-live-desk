"""The builder's daily routine, after 15:35 IST: daily bars, market regime, swing levels and signal cards, then the
swing paper journal, then the daily learning report. Publishing to the research-data branch stays a separate,
deliberate step.

    py -m builder.after_close
    py -m intraday.profile publish --push      # then, to update the live site
"""

from __future__ import annotations

import sys

from . import daily, paper, regime, report, signals


def main(argv: list[str]) -> int:
    steps = (("daily bars", lambda: daily.main(["sync"])), ("market regime", lambda: regime.main(["build"])),
             ("signal cards", lambda: signals.main([])), ("paper journal", lambda: paper.main([])),
             ("daily report", lambda: report.main([])))
    for name, fn in steps:
        print("== %s" % name)
        rc = fn()
        if rc:
            print("stopped: %s returned %s" % (name, rc))
            return rc
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
