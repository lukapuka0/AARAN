# Cross-platform offline regression tests

Use a fresh checkout and an isolated Python environment. The test dependencies
include the Ollama Python client, not an Ollama server or model. Tests do not
need API keys, a live model, paid services, or changes to any sandbox settings.

```shell
python -m pip install --only-binary=:all: -r requirements-test.txt
python -B -m unittest discover -s tests -v
```

Use Python 3.12 as the common baseline. The GitHub pull request workflow also
checks Windows on Python 3.14 separately. It uses standard hosted runners with
a read-only token, does not retain checkout credentials, and skips hosted jobs
if the repository becomes private. To reproduce a focused check of the
fixture-only research workflow:

```shell
python -B -m unittest tests.test_research_demo tests.test_research_workflow tests.test_research_persistence -v
```

Use a development branch and open a draft PR against `main`. Record the
tested commit, operating system, Python version, failures, and any expected
platform skips. Let the maintainer review and merge separately. A pass on a
hosted Windows runner does not verify a specific PC's Python installation,
Ollama setup, or elevated Windows sandbox. The existing Windows fail-closed
checks remain in place; see [the acceptance handoff](LOCAL_WORKFLOW_ACCEPTANCE_HANDOFF.md)
for the known Windows startup stall and a bounded local diagnostic.
