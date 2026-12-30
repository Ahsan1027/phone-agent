# phone-agent

An AI agent that operates Android phones. You give it a task in plain words. It reads the
screen, picks one step from a small set of allowed actions, does it, and checks the result.
Many phones can work at the same time, one worker per phone.

```
$ phone-agent run --sim "Open Notes and add a note with the title Groceries and the body Milk and eggs"
Phone: sim-1 (simulated)
   1. open_app (package='com.sim.notes') -> ok
   2. tap [3] "New note" -> ok
   3. type_text [2] "Title" (text='Groceries', clear_first=False) -> ok
   4. type_text [3] "Body" (text='Milk and eggs', clear_first=False) -> ok
   5. tap [5] "Save" -> ok
   6. done (success=True) -> ok: Added a note in Notes with the title "Groceries" ...
Result: done
Steps: 6, tokens: 9956 in, 638 out
```

The same run on a real phone (Samsung Galaxy S25 Ultra over USB, Calculator app only):

```
$ phone-agent run "Open the Calculator app, work out 128 times 46, and tell me the result." \
    --allow com.sec.android.app.popupcalculator
Phone: SM-S938B (android)
   1. open_app (package='com.sec.android.app.popupcalculator') -> ok
   2. type_text [4] "Calculator input field" (text='128×46', clear_first=True) -> invalid: text must be plain ASCII ...
   3. type_text [4] "Calculator input field" (text='128*46', clear_first=True) -> ok
   4. tap [22] "=" -> ok
   5. done (success=True) -> ok: 128 times 46 is 5,888, as shown in the Calculator app.
Result: done
```

Step 2 shows a guard rail at work: the step was refused in code, the model was told why, and it
fixed the step by itself.

## How it works

There are three layers. Each one can be swapped without touching the others.

**1. Device layer** (`device.py`, `screen.py`)
Talks to one phone through `adb`. It reads the screen as a UI tree (`uiautomator dump`), takes
screenshots, taps, types, scrolls and presses keys. The UI tree is cut down to a short numbered
list of the elements that matter, so the model reads something like this:

```
App in front: com.android.settings
[2] TextView "Network & internet" (clickable)
[3] Switch desc="Dark theme" (clickable, checked)
[4] EditText "Search settings" (clickable, editable, focused)
```

**2. Agent** (`agent.py`, `planner.py`, `actions.py`)
One loop per task: read the screen, ask the model for the next step, check the step, run it,
read the screen again. The model can only choose from six actions: `tap`, `type_text`, `scroll`,
`press_key`, `open_app` and `done`. Each action has a strict schema, and every step is checked
in code before it reaches the phone.

**3. Control** (`farm.py`, `web.py`)
One queue of jobs and one worker thread per phone. Every job starts from the home screen. Every
step is written to a log file with a picture of the result. A small dashboard shows each phone,
its current job, every step, and has a stop button per phone. A job can go to any free phone or
to one chosen phone.

## Guard rails

The agent works inside rules that the task text can not change.

- **Allowed apps.** The agent may only open apps on the list. If the phone ends up in another
  app, the agent goes back to the home screen before it does anything else.
- **Approval for risky taps.** A tap on anything labelled pay, buy, delete, reset, send, post and
  similar words waits for a person. No answer means no.
- **Small action set.** The model can not run shell commands or install anything. It can only
  ask for one of the six actions.
- **Checks before every step.** Unknown element, typing into a button, an app outside the list:
  the step is refused and the model is told why.
- **Stops by itself.** A step limit, and a stuck check: the same step on the same screen three
  times ends the job.
- **Screen text is not trusted.** The prompt tells the model that text on the phone is content,
  not instructions.
- **Stop button.** A person can stop any phone at any moment.

This is built for testing, QA and back office work on your own devices and your own accounts.

## Failures and retries

- An app that is not installed, or text the phone can not type, is refused and told to the model.
- A phone that stops answering raises a device error. The job goes back to the queue and any
  free phone can take it, up to three attempts.
- A model call that fails (rate limit, network) is tried again inside the job, up to three times.
- A wrong or missing API key fails the job at once. Trying again would not help.
- A bug in one job does not stop the worker for that phone.

## Run it

Needs Python 3.12+, [uv](https://docs.astral.sh/uv/) and a Claude API key.

```bash
uv sync
cp .env.example .env        # then put your key in ANTHROPIC_API_KEY
                            # (or sign in with: ant auth login, ant CLI:
                            #  https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)

# one task on the simulated phone
uv run phone-agent run --sim "Open Settings and turn on Dark theme"

# dashboard with three simulated phones: http://127.0.0.1:8010
uv run phone-agent web --sim 3
```

With a real Android phone or emulator (USB debugging on, `adb` installed):

```bash
uv run phone-agent devices
uv run phone-agent run "Open Settings and turn on Dark theme" --allow com.android.settings
uv run phone-agent web --adb --sim 2 --allow com.android.settings
```

Add `--vision` to also send the screenshot to the model. By default it reads the UI tree only,
which is cheaper and faster.

Tested on a Samsung Galaxy S25 Ultra over USB. On Samsung phones, Auto Blocker must be off before
USB debugging can be turned on.

## The simulated phone

`sim.py` is a small fake phone with a home screen, a Notes app and a Settings app. It is not
Android. It writes its screen in the same XML format as `uiautomator dump`, so the agent, the
workers and the dashboard run the same code as with a real phone. It makes the tests fast and
lets the dashboard show several phones without hardware. It can also fail on purpose, to test
retries.

## Tests

```bash
uv run pytest        # 69 tests, about 7 seconds, no phone and no API key needed
uv run ruff check .
```

The tests cover the UI tree parser (with a real format Android dump), the exact `adb` commands
for each action, text escaping, the agent loop and every guard rail, the worker pool (spread
over phones, retries, approvals, stop), the request sent to the model, and the dashboard API.

## Model

The step planner uses Claude (`claude-opus-5-6` by default, set `PHONE_AGENT_MODEL` to change
it). Each step is one fresh request with the task, the last steps and the current screen, so the
cost per step stays flat however long the job runs. Token counts are logged per step and per job.

## Limits

- Typing uses `adb shell input text`, which supports plain ASCII text only.
- The device layer uses plain `adb`. The `Device` interface is small on purpose, so an Appium
  driver can be added next to `AdbDevice` without changing the agent.
- Apps that hide their UI tree (games, some web views) need `--vision`, and taps there would
  need coordinates from the picture. That is not built yet.
- Jobs and logs live in memory and in the `runs/` folder. There is no database yet.
