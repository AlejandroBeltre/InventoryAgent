# Golden files

These files pin what the engine does with three synthetic items: steady, intermittent and seasonal demand. Each has 112 weeks of history with injected stockouts. A test fails when the engine starts to do something else.

| File | Pinned |
|---|---|
| `steady.json`, `intermittent.json`, `seasonal.json` | The weekly series and its stockout weeks, the calibration tier at seven moments, the forecast of every model after 112 and after 30 weeks, and the backtest of every model |
| `chronos2.json` | The same forecasts and backtests for Chronos-2. Needs the weights, so only the `chronos` workflow checks it |

A model that is added to the registry must be added here too: run the update command below.

## A golden test fails

The message lists each value that changed, and the libraries whose version is not the one the file was made with.

1. **You did not mean to change the numbers.** Fix the code. Do not update the file.
2. **You changed no code, and a library version differs.** The new release changed the forecasts. Decide whether to accept it or to limit the version in `engine/pyproject.toml`.
3. **You meant to change the behaviour.** Update the files.

## Update the files on purpose

From `engine/`, with the development install:

```
python tests/goldens.py            # shows what changed, writes nothing
python tests/goldens.py --update   # accepts it
```

Then:

1. Read the diff line by line. Every changed line must follow from what you did. A change in a model that you did not touch is a warning.
2. Commit the files together with the code that changed them.
3. Say in the pull request which values changed, why, and whether the backtest got better or worse (`pinball`, lower is better).

An update keeps the old value wherever the new one differs only by noise, so it does not matter on which computer you run it. Never edit the files by hand. CI never commits them.

For Chronos-2 on a computer with the weights: `python tests/goldens.py chronos2 --update`. Without them, push the change. The `chronos` workflow fails and its last step prints the whole new file; copy it from the log, without the time at the start of each line.

## What counts as the same

Statuses, tiers, dates, stockout weeks and quantities sold are compared exactly. Forecasts and error measures may differ by 0.002 units or by 0.01%, whichever is larger.

The tolerance was measured, not guessed. The files were made again with Python 3.12 and 3.13, with old and new releases of numpy and scipy, with the instructions of older processors switched off, and with 26 sets of random changes of the size of a rounding error in the sales. The largest difference was 0.001 in a forecast, which is its last digit, and 0.005% in an error measure. This was done without Chronos-2, whose rounding differences between processors are described in its module.

## What is not pinned

`auto_arima` with a covariate, on the seasonal item. There the rounding of the processor can decide whether the library manages to fit one of the candidate models. Another one then wins and the forecast moves by up to 25%. No tolerance can tell that from a real change. The same call is pinned for the steady and the intermittent item, where it is stable. For the same reason no backtest with a covariate is pinned for `auto_arima`.

## If the synthetic items change

A change in `engine.synthetic` or in the items in `goldens.py` changes nearly every line, and then the diff says nothing about the models. Do it in a pull request of its own.
