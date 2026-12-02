# Contributing

## Report results from your machine
The most useful contribution: run the crash tests on your machine and tell us what happened.
```bash
python -m pytest
bash validation/acceptance.sh
heatguard probe --settings <your settings file>    # optional: what your sensors report
```
Open an issue titled "Test report: <your machine>" with the SUMMARY block of the acceptance run and the probe output. The acceptance run needs no GPU: its workload is `sleep` and its sensor is a text file.

## Report a problem
Include the exact command, its full output, `heatguard status`, and the files `events.jsonl` and `keeper_events.jsonl` from the state folder.

## Change the code
* `python -m pytest` must pass (no hardware needed), and `bash validation/acceptance.sh` on Linux.
* Keep the safety rules in the README: no unmonitored work, recovery before work, a restored sensor never restarts work, monotonic time for every wait, no threshold written in code.
* Python 3.9 compatible, standard library only (rich only in `display.py`), a docstring on every function, failures logged and never silenced.
* Update the docs and the CHANGELOG in the same change.
