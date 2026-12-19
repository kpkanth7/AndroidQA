# AndroidQA

[Open the live demo](https://androidqa-rules-pilot.kpkanth7.workers.dev/) · [See the $4.99 bug](https://androidqa-rules-pilot.kpkanth7.workers.dev/#defect/3) · [Try a different cart change](https://androidqa-rules-pilot.kpkanth7.workers.dev/#playground)

I changed a button in an Android shopping app from **Increase** to **Add one**. That broke my test. Then I introduced a second bug. The cart showed three Gingerbread items, but the subtotal still charged for two.

I built AndroidQA to answer a question I kept coming back to. **Can a test recover from a UI change and still catch a bug in the app?**

In the [recorded walkthrough](https://androidqa-rules-pilot.kpkanth7.workers.dev/#defect), the original test finds **Increase** and the cart shows the expected **$59.43**. On the updated build, AndroidQA recovers from the label change to **Add one** and catches a subtotal of **$54.44**. At the verdict, select **See the calculation** to check the price and quantity of each item.

## Architecture

### How I test the app

![The Android runner reads Jetsnack controls, asks OpenAI for help when a label changes, validates the tap and sends the observed cart to a verifier with independent prices and quantities.](docs/cart.svg)

I run local builds of [Jetsnack](https://github.com/android/compose-samples/tree/924e1b5587f54f1a8b48c39aee0f30c2f503f97d/Jetsnack) on an Android 13 emulator. In the walkthrough, Python checks the product and quantity controls first. The [recovery step](src/qa_agents/cart_recovery.py) gives the model one permitted replacement label to accept or decline. The [runner](src/qa_agents/run_cart.py) checks the cart and button again before tapping. In the [separate selector experiment](src/qa_agents/android_pilot.py), the model chooses among three candidates or abstains.

The model never sees the expected subtotal. The [verifier](src/qa_agents/cart.py) calculates the subtotal in cents from a [test fixture](journeys/jetsnack.json) and compares it with the items, quantities and subtotal Android reports. A wrong price fails the test. A missing price leaves it **inconclusive**.

### What runs when you open the demo

![Python packages verified traces for a Cloudflare Worker. The browser can replay them or request a live decision. The Worker reserves a SQLite quota slot before calling Groq.](docs/hosting.svg)

The shopping walkthrough uses real emulator captures. For the [settings demo](https://androidqa-rules-pilot.kpkanth7.workers.dev/#lab), I tried running Python on Workers Free. The eight simulations used 16–78 ms of CPU each against a 10 ms limit. I moved execution and verification to [build time](scripts/stage_worker.py). The [Worker](cloudflare/replay.mjs) served the same results in 0–1 ms of measured CPU per replay.

**Ask Groq** makes one live decision on a fixed example. It never taps a device. Both live buttons share 24 attempts per UTC day. A SQLite-backed Durable Object [reserves each attempt](cloudflare/decisions.mjs) before the call. If the counter is unavailable, the call stops. You can still review the recorded cart cases.

## What I measured

In my first pilot I ran ten conditions three times per strategy, using scripted screens and real OpenAI decisions for the model-assisted runs. Nine trials per strategy contained a defect. A test that stopped before reaching the bug counted as a miss.

| Strategy | Defects caught | Healthy runs passed | Model calls |
| --- | ---: | ---: | ---: |
| Exact label | 6/9 | 6/18 | 0 |
| One retry | 6/9 | 12/18 | 0 |
| Model on every run | 9/9 | 18/18 | 30 |
| Exact label, then model | 9/9 | 18/18 | 9 |

On this one cart journey, the hybrid approach caught the same defects with **21 fewer model calls**. All four strategies withheld a pass when the subtotal was missing.

I also ran each strategy once on each of four Android builds. Both model-assisted strategies caught the seeded undercharge. The other two stopped at the renamed button. That's a small emulator check, and the target stayed in the same position.

[Scripted trials](evaluation/synthetic.jsonl) · [Android trials](evaluation/android.jsonl) · [Full results](evaluation/results.json)

### Could the test just pick B?

The correct button was B in every Android trial above. I [rotated the choices](evaluation/v2/protocol.json) so the target appeared equally often at A, B and C. The phone layout stayed the same.

I recorded [12 fresh Android runs](evaluation/v2/android.jsonl) across four builds. Each time, the runner tapped the verified button. I scored six strategies against those same captures. Always picking B worked **4/12** times. Recognizing known labels like “Add one” worked **12/12**, so the hybrid needed zero model calls on these builds.

On 36 scripted inputs with unfamiliar labels and ambiguous controls, the hybrid checked known labels first and asked the model only when none matched. It caught all 9 defect trials (three defects in three orders each) using 15 of the 36 [recorded responses](evaluation/v2/decisions.jsonl). The model alone caught the same defects, but it proposed a tap in all three orderings of a cart with two valid buttons. The hybrid stopped each time.

[Compare all six strategies](evaluation/v2/results.json) · [Replay code](src/qa_agents/cart_pilot_v2.py)

### Other apps

I used a second shopping app, VintageX, to [test regressions](src/qa_agents/run_builds.py) including a cart that disappears after restart and an order confirmation that appears before checkout.

I wanted to check a bug I hadn't introduced myself, too. I [reproduced a percentage bug](https://github.com/FossifyOrg/Calculator/issues/160) in Fossify Calculator 1.0.2 and checked the fix in 1.3.0. I recorded [four completed runs](evaluation/fossify.jsonl) across the two releases. One additional attempt was inconclusive when the app stopped responding.

## Run it locally

With Python 3.10 or newer, you can reproduce the results and open the walkthrough without an emulator or API key.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m qa_agents.pilot_report
python -m qa_agents.cart_pilot_v2
python -m pytest -q
python -m qa_agents.demo --rule-only
```

Open [localhost:7860](http://localhost:7860/). Both reports replay saved decisions and check the published metrics. [GitHub Actions](.github/workflows/tests.yml) also runs the offline checks and saves the results and JUnit report for seven days.

<details>
<summary>Reproduce the subtotal failure on Android 13</summary>

Use a disposable English (US) API 33 emulator with the Android SDK, Java and ADB installed. Set the serial to the one shown by `adb devices`. This installs two builds with the same app ID on that emulator.

```bash
export ANDROID_SERIAL=emulator-5562
git clone --filter=blob:none --sparse https://github.com/android/compose-samples.git artifacts/shopping/compose-samples
git -C artifacts/shopping/compose-samples sparse-checkout set Jetsnack
git -C artifacts/shopping/compose-samples checkout --detach 924e1b5587f54f1a8b48c39aee0f30c2f503f97d
python scripts/seed_jetsnack.py --renamed-subtotal
(cd artifacts/shopping/compose-samples/Jetsnack && bash gradlew :app:assembleDebug)
(cd artifacts/shopping/renamed-subtotal/Jetsnack && bash gradlew :app:assembleDebug)
python -m qa_agents.regression_report renamed-subtotal --serial "$ANDROID_SERIAL"
```

The comparison runs the original build once and the changed build twice. It uses a fixed replacement choice so you can reproduce the failure offline after building the APKs. Expect exit code 1 for the subtotal regression.

</details>

## Credits

I started with a [Python QA scaffold](https://github.com/Himanshu200102/Multi-Agent-QA-System) and added Android execution, selector recovery, independent checks and the evaluation you can replay here. The shopping defects are deliberate changes to local copies of the sample apps.
