# DockScreen 0.5.3

![DockScreen](assets/dockscreen-logo.svg)

[Русская инструкция](README_RU.md)

Version 0.5.3 adds audit fixes, a shared docking/ADMET environment and PyTorch auto/gpu/cpu selection. See [environment/device setup](docs/environment_device.md). Windows x64 / Python 3.12 / CPU workflows were tested; CUDA execution is experimental and has not been validated on a real GPU. Full Linux/macOS installation remains unverified.

Version **0.5.3** includes optional QSARtuna training and library screening. Packaged downloads are provided through [GitHub Releases](https://github.com/Kirill-K-ITMO/DockScreen/releases); installation from a release or a source checkout is described below.

DockScreen helps you prepare small molecules, dock them to prepared proteins, and explore the resulting candidates. Start with the numbered terminal menu; commands for repeatable runs are included below.

The tools answer different questions:

| Step | What it does | What you get |
|---|---|---|
| Docking | Places a molecule in a chosen region of a protein and scores the poses | Poses and docking scores |
| ADMET, optional | Predicts selected absorption, distribution, metabolism, excretion and toxicity properties from SMILES | Model scores and predicted properties |
| Pareto, optional | Applies your limits, then removes a candidate if another is at least as good in every objective and better in at least one | A front and reasons for every exclusion |
| SMAA, optional | Repeats ranking with many possible preference weights | How often each candidate occupies each rank or enters your top-N |
| QSAR, optional | Learns quantitative activity or active/inactive labels from your data, then screens a separate library | Compared models, activity predictions or classifier scores |

These are computational decision aids. They do not establish measured activity, selectivity, clinical safety or a successful drug.

## 1. Install and open

After publication, download **0.5.3** from [GitHub Releases](https://github.com/Kirill-K-ITMO/DockScreen/releases/tag/v0.5.3).
For Windows, the archive with Vina is the simplest option. Git is only needed
for the optional clone method below. Python and Python dependencies are installed
separately; they are not bundled in either archive.

### Windows: download a release

1. Install **Python 3.12, 64-bit**, with the **Python launcher** from [python.org](https://www.python.org/downloads/windows/). In PowerShell, check that `py -3.12 --version` prints Python 3.12.
2. On the release page, expand **Assets** and download **`DockScreen_0.5.3-Windows-with-Vina.zip`**. It includes the tested Vina executable. The `DockScreen_0.5.3-source.zip` and GitHub's **Source code** archives contain source files and require Vina separately.
3. Extract the archive into a writable folder and open the extracted **`DockScreen`** folder containing `INSTALL.cmd` and `main.py`. Do not launch from inside the ZIP.
4. Run **INSTALL.cmd** and wait for completion. Internet access is needed to download dependencies. The installer creates `.venv` for docking and analysis. The current installer asks about optional ADMET (same `.venv`) and QSARtuna (`.venv-qsar`); answer `y` to include each, or Enter to skip it.
5. Run **CHECK.cmd**. Once the readiness check succeeds, run **START.cmd**. Enter a menu number and press Enter; enter `0` to exit.

The release also provides **`SHA256SUMS.txt`**. You can compare a downloaded archive
with its listed SHA-256 using PowerShell:

```powershell
Get-FileHash .\DockScreen_0.5.3-Windows-with-Vina.zip -Algorithm SHA256
```

<details>
<summary>Alternative: source installation (Git / Windows / Linux)</summary>

With Git installed, open a terminal in the folder where you want to keep DockScreen:

```bash
git clone --branch v0.5.3 --depth 1 https://github.com/Kirill-K-ITMO/DockScreen.git DockScreen
cd DockScreen
```

This selects the fixed **v0.5.3** release. The tag becomes available when the release is published.
Without Git, download the release's **Source code (zip)** and extract it; then open
the folder containing `main.py`. A source checkout does not contain Vina or Python
environments.

**Set up Vina before the readiness check.** Download the executable for your operating
system from the [official AutoDock Vina 1.2.7 release](https://github.com/forlilab/AutoDock-Vina/releases/tag/v1.2.7).
Create a `tools/` folder if needed. For Windows, place the executable at
`tools/vina.exe` and save this in `settings/app_settings.json`:

```json
{"vina_executable": "tools/vina.exe"}
```

For Linux, use a native Linux executable at `tools/vina`, make it executable with
`chmod +x tools/vina`, and set `{"vina_executable": "tools/vina"}` instead. Paths in
this setting are relative to the **project folder**, not the `settings` folder.
An executable already available on PATH can instead be configured as `"vina"`.
Keep the applicable Vina licenses and notices when redistributing it.

On **Windows**, continue from the project folder:

```powershell
.\INSTALL.cmd
.\CHECK.cmd
.\START.cmd
```

On **Linux**, with Python 3.12 installed:

```bash
python3.12 scripts/install.py --interactive
./.venv/bin/python main.py --check
./.venv/bin/python main.py
```

Run the last command once the readiness check succeeds. The `.cmd` launchers are
for Windows. Choose optional ADMET and/or QSARtuna during installation when needed;
neither is required for docking.

</details>

Docking/ADMET dependency pins are in **pyproject.toml**, in the `docking`, `admet` and `test`
groups. The installer reads this list; optional QSARtuna has a separate pinned environment profile. The installer combines docking and ADMET in `.venv`; QSARtuna remains separate because Jazzy pins RDKit 2024.3.1 while ADMET requires >=2025.9.5. See the [verified dependency and device policy](docs/environment_device.md). A `pip install dockscreen` installation is not
part of release 0.5.3; use one of the GitHub methods above.

To install all components, one command is enough:

```powershell
.\INSTALL.cmd --all
```

Or use `py -3.12 scripts/install.py --all`. Add `--dry-run` to inspect the plan
without downloads or changes. `--admet` and `--qsar` select individual optional
components; the main application is always installed. Matching existing local
environments are checked and retained. Different versions require an explicit
`--update-existing`; shared/linked environments are rejected. Run `START.cmd`
after installation. Vina is included in the Windows-with-Vina archive; the
source-only archive still requires a separately configured Vina executable.

## 2. Find your files

```text
DockScreen/
  START.cmd                  open the menu
  INSTALL.cmd                install the environments
  CHECK.cmd                  check the setup
  pyproject.toml             docking/ADMET dependency groups
  settings/
    app_settings.json        Vina executable path
    cpu_settings.json        CPU allocation
    ligand_import.json       optional custom molecule-CSV mapping
    PARETO_CRITERIA.csv      your editable Pareto criteria
    PARETO_PARAMETERS.csv    available-parameter catalogue, created when needed
    screening_workflow.json  ADMET pre-filter and QSAR-to-docking defaults
    qsartuna_environment.json pinned QSAR environment profile
    receptors/
      JAK1_3EYG.txt          receptor box/settings
      JAK2_6BBV.txt
  data/
    ligands.csv              molecule names and SMILES
    proteins/                prepared receptor .pdbqt files
    ligand_sources.csv       provenance of bundled molecules
    receptor_sources.json    provenance of bundled receptors
  tools/vina.exe             Windows docking executable, if supplied
  output/runs/               separate folders for saved runs
```

Use **settings/** for editable configuration and **output/** for results. Settings created for an individual run are under `output/runs/RUN/settings/`; exact settings used by an analysis are also saved with that analysis. Existing result snapshots are evidence of an earlier calculation: do not edit them to change a new analysis.

The bundled example contains 40 molecules and independently evaluated JAK1_3EYG / JAK2_6BBV receptors. It is a technical example, not a validated activity or selectivity benchmark. Keep the source tables when redistributing it. Receptor preparation and stereochemistry limitations are recorded in [example provenance](docs/test_data.md).

## 3. Run your first docking

1. Open **START.cmd**.
2. Choose **9 — Readiness check**. Resolve missing files before calculating.
3. Choose **1 — Docking**.
4. Select a receptor by its number, or `all` for all listed receptors.
5. Select molecules by their numbers or `all`. Read the readiness summary and confirm the run.
6. When asked **Generate reports?**, answer yes to get HTML/CSV reports.
7. The next question offers optional **ADMET**. Answer yes to add local predictions, or no to finish with docking alone.
8. Note the printed result path. Open the HTML in a browser or CSV in a spreadsheet.

Different receptors are evaluated separately. A failure for one receptor does not erase successful results for another. Each run has a separate folder inside `output/runs/`.

**Reading a score:** for the same receptor and compatible protocol, `−8` is a lower, more favourable docking score than `−6`. The minus sign matters. A score limit `≤ −7` admits `−8` and rejects `−6`; exactly `−7` passes. A docking score is not a measured binding affinity. Any displayed Ki/pKi is a score-derived estimate, not an independent experiment.

## Work progress

Terminal menus and panel labels are in English.
During ligand preparation and docking, a rotating abstract ASCII molecule appears
above the completed-work progress bar. The bar advances only after a task finishes,
not with each animation frame. The same molecule is used for ADMET.
The ADMET panel shows the real progress bar, phase,
cache count, failures and elapsed time. It is decorative, not the current candidate.
Environment checks and model loading do not display invented percentages. Prediction
counts advance after completed batches and refer to unique structures. Redirected
output and limited terminals use plain phase/count messages. Set
DOCKSCREEN_NO_ANIMATION=1 to disable motion.

![Interface preview — sample numbers](assets/admet-panel-preview.gif)

## 4. Use your own molecules and receptor

Replace or copy `data/ligands.csv` with a **UTF-8 CSV**:

```csv
name,smiles
ethanol,CCO
ethylamine,CCN
```

`name` is your label; `smiles` describes the structure. Duplicate names remain separate numbered rows. Comma, semicolon and tab separators are supported for molecule input. If a field contains the separator, quote it using normal CSV rules. Custom headers can be configured in `settings/ligand_import.json`; an example is in `settings/examples/ligand_import.json`. A CSV containing only molecule SMILES is a docking input, not an already completed docking report.

For a new receptor, put a **prepared** `MY_RECEPTOR.pdbqt` in `data/proteins/` and its box file `MY_RECEPTOR.txt` in `settings/receptors/`. Names must match. DockScreen prepares ligands, **not proteins**. Choose box coordinates for your binding site; copying example coordinates onto another protein does not locate that site.

```ini
center_x = 10.96
center_y = 14.23
center_z = -14.78
size_x = 20
size_y = 20
size_z = 20
scoring = vina
seed = 42
cpu = 1
```

Those coordinates illustrate the format only; lengths are in angstroms. For several sites/settings on one receptor, use `settings/receptors/MY_RECEPTOR/PROFILE.txt` and select `MY_RECEPTOR@PROFILE` in the command line.

## 5. Add ADMET later, without repeating docking

Choose **14 — Local ADMET / HTML report**, select a saved run, then choose prediction for all molecules or best N for one target. “Report only” uses already saved matching ADMET. It does not predict missing values.

The ordinary docking HTML has **Docking / ADMET** tabs. In ADMET, open the metric selector to search and choose columns. By default it shows DILI, ClinTox and Bioavailability_Ma. This changes the display only; CSV retains all available predictions.

**Example:** `Bioavailability_Ma = 0.70` is a classification-model score on a 0–1 scale. It is **not 70% oral bioavailability**, nor a verified 70% chance of success. Larger values favour the model's positive class. DILI, ClinTox and hERG are also model signals; smaller values are preferred in the default scenario. They are not calibrated individual clinical-risk probabilities.

Predictions are local and may reuse the project's matching cache. An invalid structure or failed prediction keeps an error status; it does not become zero. ADMET-AI is heavy: input batching does not remove the model ensemble from memory.

## 6. Choose Pareto goals and limits

Choose **15 — Pareto selection from CSV** and select a saved run. The program supplies an editable criteria CSV and a parameter catalogue. Edit the CSV, save **CSV UTF-8**, then run item 15 again and apply it to one target/protocol. You do not repeat docking or ADMET.

The default scenario **user-default-v3** is:

| Parameter | Allowed values | Prefer |
|---|---|---|
| docking_score | ≤ −7 | smaller |
| DILI | ≤ 0.5 | smaller |
| ClinTox | ≤ 0.5 | smaller |
| Bioavailability_Ma | ≥ 0.5 | larger |
| hERG | ≤ 0.5 | smaller |

These are editable screening choices, not clinical standards. Equality passes. A missing active value excludes the row with a reason. **Zero acceptable candidates is a valid result**: inspect the reasons or deliberately revise your criteria; the program does not silently loosen them. A run of the bundled 40-molecule example can produce an empty set under these five limits.

New criteria CSV templates use English headings and values. Older Russian CSV settings remain supported:

| Column | What to enter |
|---|---|
| Parameter | Exact ID, for example `DILI` |
| Use | `objective` = optimize; `constraint` = filter only; `display` = ignore |
| Direction | `min`, `max`, or `range` for an objective |
| Minimum / Maximum | Inclusive lower / upper limits; blank means no limit |
| Target from / Target to | Desired interval for `range`; distance is zero inside it |
| Notes | A note; it does not change calculation |

For Bioavailability_Ma ≥0.5, enter `0.5` in **Minimum**. For hERG ≤0.5, enter `0.5` in **Maximum**. For docking ≤−7, enter `-7` in **Maximum**. Do not put a threshold into the desired-interval columns.

The generated delimiter is `;`. If Excel puts everything into one column, import “From Text/CSV”, select UTF-8 and semicolon. Keep the parameter IDs unchanged. To add another parameter, copy its row from the catalogue. Repeated IDs are rejected.

**What is a front?** Ignoring limits just for this illustration, compare docking (smaller) and bioavailability score (larger): A=`(−8,0.4)`, B=`(−7.5,0.6)`, C=`(−7,0.3)`. A and B trade advantages, so both are on the front. A is better than C in both objectives, so C is dominated. Pareto alone assigns no weights and declares no single winner. Several objectives can leave a large front.

Outputs are under `RUN/pareto/selection-.../`: `front.csv`, `feasible.csv`, `all_candidates.csv`, exact criteria/settings, and a read-only `report.html` with candidate dossiers. User criteria are applied through item 15 or an explicit CLI path; automatic post-docking selection uses the named default scenario, not a silently edited global file.

## 7. Explore preferences with SMAA

Choose **16 — Pareto + SMAA**. First create a settings template, inspect it, then select the separate action to execute. The same criteria CSV controls objectives and limits. Only one target/protocol is analysed at a time.

SMAA considers **all** acceptable candidates, including dominated rows. It holds their predicted properties fixed and varies how much each objective is valued. For every candidate it saves the share of scenarios at first place/top-N, mean and median rank, rank quantiles and the complete rank distribution.

**Example:** a top-5 share of `0.65` means 65% of the sampled preference scenarios allocated that candidate a top-5 place. It does **not** mean a 65% probability of experimental success. Three exactly tied candidates competing for first place each receive `1/3`, independent of row order. Excluded rows have blank/null SMAA metrics, not last place. If you request top-10 with only six acceptable candidates, the applied N is six.

The separate JSON contains `worst` (desirability 0), `best` (desirability 1), and `alpha` for every objective. For example, a decreasing docking scale with worst=`−6`, best=`−10` gives score `−8` desirability `0.5`. Values outside the anchors saturate at 0/1. For a target interval, the scale describes distance from that interval, with best distance 0.

Automatic anchors use observed values for the chosen protocol **before limits** and remain fixed in the saved JSON. Constant data use an explicitly recorded expansion; an all-inside target interval uses worst distance 1. Check these exploratory scales before interpreting results. Creating a new template after changing criteria is an explicit action; preserve anchors if comparing only the effect of changed limits.

Default weights are **Dirichlet(alpha=1)**, uniform on the weight simplex; that is a chosen preference assumption, not an absence of assumptions. Scores are added after scaling. Such a model allows compensation between properties inside the accepted set. Correlated endpoints can reinforce overlapping information. Clipping can turn raw dominance into equal desirability. Exact float64 ties share rank positions; quantiles use the inverse discrete rank CDF.

Results are in `RUN/smaa/analysis-.../`: start with `SUMMARY.txt` and `candidates.csv`; `results.json`, `rank_acceptability.csv`, copied settings, source hashes and method/library versions support reproduction. Seed and scenario count are recorded. Monte Carlo standard errors quantify numerical integration of preferences, **not** ADMET prediction errors. No unsubstantiated property-error model is added.

## 8. Already have a DockScreen docking CSV?

Choose **17 — CSV report → ADMET / Pareto / SMAA**, select your report, then choose ADMET only, ADMET + Pareto, ADMET + SMAA, or ADMET + Pareto + SMAA. Docking and conformer preparation are not repeated. A new `output/runs/csv-import-.../` retains the original CSV and optional sidecar; source files stay unchanged.

This accepts DockScreen's native report CSV, not arbitrary spreadsheets: `name`, `smiles`, `<target>_delta_g` and companion Ki/pKi columns must be present. It uses the docking score, ignores imported ADMET numbers as verified predictions, then runs the usual local ADMET pipeline with its cache policy. CSV cannot restore a complete docking protocol or extra score precision: the imported protocol is explicitly marked unknown. Prefer the original saved JSON run when available.

Keep `report.csv.notes.json` next to `report.csv`. The checksum-bound marker permits reversible decoding of protected text. A mismatch is rejected. Without it, text is preserved literally, including apostrophes that may affect SMILES. A checksum does not authenticate the author of a file.

Automatic SMAA in item 17 announces and saves observed fixed scales, alpha=1, 10000 scenarios, seed=42 and top-N=10. To inspect scales first, use **import only** through CLI, then items 14, 15 and 16 separately.

## Optional QSARtuna training and screening

Choose **18 — QSARtuna training / model screening**. Train regression or classification
models on your own activity CSV, compare nested-validation results, choose a model,
and separately screen a library. Saved-model screening does not repeat training.

If QSARtuna was skipped during installation, add its separate environment:

```powershell
py -3.12 scripts/install.py --qsar
```

The same `INSTALL.cmd` wizard can include QSARtuna, or use `INSTALL.cmd --all`
for docking + ADMET + QSARtuna. No separate QSAR installation step is required.

Menu **18 → 6** guides you through task, column mapping, endpoint/units or class labels, model subset, preparation,
training, selection and an optional library. Menu **18 → 5** uses a saved model.
For saved-model screening, enter the complete model bundle directory ending in
`qsar/models-.../MODEL_ID/model`, as printed after selection, rather than the training run directory.
Docking and ADMET are separate actions. Regression predicts activity values;
classification predicts active/inactive with a model score, without independently
calibrated experimental probabilities. Three columns `name,smiles,activity` suffice:
row IDs are assigned automatically. Class proportions are preserved in grouped
train/test and CV splits, subject to indivisible groups and rounding.
Threshold/top-N filtering is explicit; invalid rows remain visible.

See [QSAR setup, data policies and CLI examples](docs/qsar.md) for details, model
loading precautions and the exact nested-CV protocol. Eight regressors and eight
classifiers are available, including CatBoost, XGBoost, SVC and Chemprop.
Select molecular feature sets as well as models. RF searches up to 2000 trees.
The terminal shows a rotating abstract molecule with one changing status line.
Library screening streams CSV data in batches, without a file-size/row-count cap;
all rows and errors are retained. Training retains its 10000-row limit.
QSAR has no automatic time limit. To resume an interrupted training run, use
**18 → 3** with the same run folder and confirm reuse of verified completed models,
or pass `--qsar-train RUN --qsar-resume`. Unfinished model families restart.
There is no custom ensemble or applicability-domain claim.

In **0.5.3**, after choosing a screening library you can optionally apply ADMET
filters: Bioavailability_Ma ≥ **0.30**, DILI ≤ **0.85**, ClinTox ≤ **0.85**.
Each limit is optional and editable. These are model scores, not percentages or
clinical safety guarantees. The original CSV stays unchanged; a full audit and
a filtered library are saved separately. These defaults do not change Pareto settings.

After QSAR, a table counts predictions in consecutive score intervals. Choose
**1 — Prepare docking** or **0 — Return to main menu**. The initial classifier
threshold for docking is **0.75**; the program shows the molecule count before
confirmation and opens the usual receptor/configuration setup. For regression,
choose a threshold in the model's units and its direction. Earlier threshold/top-N
selections remain in effect. **18 → 7** reopens saved screening results to choose
a docking subset without repeating ADMET, QSAR or training.

## HTML and readable document names

HTML is generated automatically after a successful analysis. Item 15 produces
Pareto HTML. In item 16 choose 2 for Pareto + SMAA, or 3 for SMAA only. In item 17,
option 4 runs ADMET + SMAA; option 3 runs ADMET + Pareto + SMAA. CSV constraints
apply in either mode; SMAA ranks the entire feasible set, not just the front.
SMAA-only does not produce a separate Pareto report. Empty results still have an
HTML report explaining exclusions, without invented ranks.

Open the HTML path printed at completion. Each analysis has a `documents/`
folder containing readable copies of the report, tables, results and settings.
`INDEX.json` lists their names and checksums. Short canonical names such as
`results.json` and `criteria.csv` remain stable for the program. Existing analyses
are not renamed automatically.

Example: `SMAA__2026-11-18_18-30-00Z__JAK2_6BBV__a1b2c3d4__report.html`.
Fields are type, UTC date/time (Z), target, short analysis ID and document role.
A shared ID groups documents from the same analysis. Unsafe target characters
are replaced. Types include DOCKING, DOCKING-ADMET, ADMET, PARETO, SMAA,
PARETO-SMAA, HITS and RESULTS (ZIP). ADMET uses molecular-properties because
these predictions are receptor-independent; combined targets use multiple-targets.
Editable settings keep stable names under `settings/`.

Keep CSV and its paired `.csv.notes.json` together; do not rename only one file.
ZIP includes the named documents and index. For CLI SMAA-only use `--smaa-run`
with `--smaa-only`. CSV mode `--csv-analysis-mode smaa` runs local ADMET + SMAA
without a separate Pareto report.

## 9. Save results and troubleshoot

Use **6 — Export ZIP** for the selected run. A result archive includes compact provenance, reports, applicable poses and completed analyses; it excludes environments, model weights and cache. It is not a full cache backup. Keep source JSON, receptor/box files and referenced poses when retaining the complete calculation record.

- **“No completed runs”**: finish docking, or import a native report using item 17. A plain ligand CSV is not a completed run.
- **Empty Pareto/SMAA set**: read exclusion reasons; a strict limit or missing active property may exclude every row.
- **ADMET fails**: check `.venv` (or your explicit legacy ADMET interpreter), the reported error and available RAM. Docking results remain saved.
- **Vina not found**: check `tools/vina.exe` and `settings/app_settings.json`, then run CHECK.cmd.
- **Too much memory**: reduce the feasible SMAA set with meaningful criteria, or partition docking input into independent runs. Merely displaying fewer rows does not reduce the calculation.
- **Interrupted**: Ctrl+C stops between calculation batches where supported. Completed cache entries can be reused. An incomplete SMAA is not published as successful.

Use one application instance per project directory. CPU budget applies to that instance, not to every program on the computer. In `settings/cpu_settings.json`, `{"cpu_budget":4,"cpu_per_job":1}` permits up to four one-thread Vina jobs when the worker count is four. Raising threads per job reduces simultaneous jobs.

## Commands for saved or automated runs

Open PowerShell **in the project folder**. These Windows examples use the environment made by INSTALL.cmd:

```powershell
# Check and dock the bundled examples.
.\.venv\Scripts\python.exe main.py --check --vina tools/vina.exe
.\.venv\Scripts\python.exe main.py --run --vina tools/vina.exe --ligands data/ligands.csv --receptors JAK2_6BBV --cpu-budget 4 --cpu-per-job 1 --workers 4 --exhaustiveness 8

# Copy the printed run path into $run; replace this example placeholder.
$run = "output/runs/YOUR_SAVED_RUN"
.\.venv\Scripts\python.exe main.py --admet-run $run
.\.venv\Scripts\python.exe main.py --pareto-run $run --pareto-criteria settings/PARETO_CRITERIA.csv --pareto-target JAK2_6BBV

# Create a NEW scales file, inspect it, then run SMAA separately.
.\.venv\Scripts\python.exe main.py --smaa-template $run --pareto-criteria settings/PARETO_CRITERIA.csv --smaa-settings "$run/settings/MY_SMAA.json" --pareto-target JAK2_6BBV
.\.venv\Scripts\python.exe main.py --smaa-run $run --pareto-criteria settings/PARETO_CRITERIA.csv --smaa-settings "$run/settings/MY_SMAA.json" --pareto-target JAK2_6BBV

# Or analyse a native saved docking report in a new imported run.
.\.venv\Scripts\python.exe main.py --csv-analyze "C:/my_reports/report.csv" --csv-analysis-mode pareto+smaa --pareto-target JAK2_6BBV
# Import alone: add ADMET and inspect scales later through items 14/15/16.
.\.venv\Scripts\python.exe main.py --csv-import "C:/my_reports/report.csv"
```

Use `--pareto-protocol ID` if a target has several protocols. Add `--export-zip results.zip` to a supported calculation/analysis command; an existing ZIP needs `--overwrite-zip`. `--pareto-template RUN --pareto-criteria NEW.csv` creates criteria separately. `python main.py --help` lists options. On Linux, in an appropriately installed environment, replace `.\.venv\Scripts\python.exe` with `./.venv/bin/python` and select the native Vina executable.

<details>
<summary>Technical limits, provenance and verification</summary>

Up to 100000 input rows is an input-size limit, not a guarantee of ranking 100000 feasible alternatives. Dense SMAA rank accumulation needs O(n²) memory for the **feasible** set. Its estimate is checked against 256 MiB before allocating that matrix; total process memory can be higher. Limits also apply to scenarios/objectives/batch sizes; check saved configuration. Large-library throughput has not been validated.

The installer refuses to modify shared environments connected by links. Install into a clean folder for a separate installation.

### Ligand preparation

Menu **22** saves project settings in `settings/preparation.json`. Defaults are `{"workers":4,"timeout":900,"retry":"skip"}`. Each active worker reserves one CPU within the application's shared project budget (menu **10**). Separate application instances have separate budgets. Workers are started on misses and reused. Canonical duplicates share a computation within a batch. New, cached, skipped, errors and duplicates are separate counts. Timeouts are a subset of new errors. ETA can change sharply when moving from hits to slow calculations.

The per-ligand deadline starts on dispatch after identity checks, file lock and CPU admission. It includes cold worker startup, validation in the worker, embedding, UFF and writing PDBQT. The parent kills an overdue worker, then starts another on demand. Stage limits reserve up to 12%, 8%, 6% and 3% of remaining time for subsequent work at the first and second embedding and UFF attempts, respectively. Divide each reserve by 1 + (heavy atoms + 3 × rotatable bonds) / 60. Unused time carries forward. A stage can time out early. This scheduling heuristic never changes ETKDGv3, the seed, iteration limits or convergence checks. Native calls are never resumed from partial coordinates.

- `skip` reuses completed failures for identical scientific parameters. A longer limit reopens timed-out work.
- `timeouts` retries all prior timeouts. `all` retries all failures. Both reuse valid successes. Explicit force bypasses both decisions.
- Crashes, interrupted attempts, startup timeouts and unclassified infrastructure errors are retried. The SQLite attempts journal retains the reason. Only exact known embedding and UFF errors from 0.5.2 are reusable.

Keep the local v1 database with its project. No bulk migration is required. The former implementation hash and timeout 180 in the key identify the reviewed 0.5.2 protocol. Actual execution limits are recorded separately. Changing chemistry requires a new protocol identifier. Identity, versions, graph policy, platform, seed, optimization settings, checksums and PDBQT are checked. Cross-platform byte identity is not assumed.

Vina tasks have configurable timeouts. Cache reuse depends on molecular identity, engine, settings and implementation. Keep caches on local storage; partition independent cluster jobs into separate projects, outputs and caches. PyTorch neural modules can select CUDA; ordinary Vina has no GPU acceleration here. There is no MPI or automatic multi-node distribution. [Slurm example](examples/slurm_screening.sh) needs adaptation to your scheduler.

Preparation does not select pH-dependent microstates, enumerate tautomers/stereoisomers or repair unsuitable proteins. A connected valid structure is not evidence of chemical stability. The included technical receptor example has documented preparation gaps. Score-derived Ki/pKi uses 298.15 K as a conversion parameter, not a Vina simulation temperature; see [conversion details](docs/affinity_estimates.md).

SMAA checks source hashes before/after reading and before publishing. It records fixed scales, exact criteria, PCG64, Dirichlet parameters, seed and method/library versions. Identical numerical reproduction needs the same inputs and computation environment; timestamps/UUIDs differ. Temporary incomplete analyses are not exported as successful.

Testing instructions and dependency groups are defined by the project tooling. The tests and real-Vina verification check technical behaviour, not scientific prediction accuracy. `.\.venv\Scripts\python.exe verify_screening.py --vina tools/vina.exe` runs a small technical docking check. Source packaging uses `scripts/source_release.py`; publication is a separate action.

Method references: [SMAA-2](https://doi.org/10.1287/opre.49.3.444.11220), [implementing SMAA](https://doi.org/10.1016/j.ejor.2005.12.037). Scientific sources, model limitations and example-data attribution remain in [references](docs/references.md) and [data provenance](docs/test_data.md).

</details>

## Author and licenses

Sole software author and developer: **Kirill V. Karkhanin**. Original application code is under [MIT](LICENSE). Preserve [AUTHORS.md](AUTHORS.md), [CITATION.cff](CITATION.cff), [third-party notices](THIRD_PARTY_NOTICES.md), [licensing details](docs/licensing.md), and the applicable files in `licenses/`. Dependencies, AutoDock Vina and structural data retain their own terms.
