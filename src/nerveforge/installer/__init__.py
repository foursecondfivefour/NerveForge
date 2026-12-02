"""NerveForge's installer: a sequence of small, reversible, explainable steps.

The old installers were three shell scripts, one per platform, and the only way
to learn what they would do was to read them. This package replaces them with
one Python program that runs everywhere Python runs (the bridge already needs
it) and that can answer three questions before it touches anything:

* **what will happen** — `nerveforge install --plan` prints every step, what it
  found, and what it would change;
* **what happened** — every step is recorded with the reason it was skipped,
  succeeded or failed;
* **how to undo it** — `nerveforge install --uninstall` removes what the
  installer created, and nothing else.

Layout, by responsibility:

``steps``
    The step model itself: one dataclass, three outcomes, and the `Report` that
    the CLI and the tests both read.
``detect``
    The environment probes, each returning a fact and never raising.
``actions``
    The steps: system checks, tunnel choice, workspace, launcher, first start.
``menu``
    The interactive prompts, and the rule that nothing is installed without a
    yes.
``cli``
    Argument parsing and the two entry points (`main`, `uninstall_main`).

Two things this package deliberately does not do: it never edits `PATH`, and it
never installs something the operator did not confirm. Anything it downloads
goes into the user data directory, the same place the panel already puts
`cloudflared`.
"""
