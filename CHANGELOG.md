# Changelog

## 0.5.3 — 2026-12-26

- Parallel ligand preparation, adaptive hard deadlines and persistent failure retry policy. Preserves compatible v1 artifacts.

## 0.5.2 — prepared 2026-12-02

- Defer the optional QSAR deserializer import until after bundle, environment and explicit trust checks, so rejection-path tests also run in base-only installations without dill.
- Verify retained QSAR backend/source and the complete dependency lock, including VCS dependencies. Reject linked package destinations before updates while retaining normal POSIX venv aliases.
- Preserve CLI ADMET/QSAR interpreter overrides in the interactive QSAR wizard. Record requested device and explicit non-execution for libraries without usable structures.
- Stop on resource failures inside row recovery; preserve operation-local device diagnostics and cancellation without changing scientific settings or silently retrying on CPU.

- Share docking and optional ADMET in the main environment with RDKit 2026.3.6 / NumPy 1.26.4 / SciPy 1.16.0 and a resolved Windows dependency lock. QSARtuna remains isolated: its Jazzy dependency pins RDKit 2024.3.1, conflicting with ADMET-AI 2.0.1.
- Separate PyTorch wheel selection (`--torch-build cpu|cu132`) from runtime `--torch-device auto|gpu|cpu` and persistent menu19 settings. Preserve external GPU visibility, record requested/actual execution in provenance/cache identities, and report unavailable CUDA or compute failures without a CPU retry. Vina remains a CPU engine.
- Record QSAR fitting/device method v4. Old bundles retain guarded inference compatibility in their matching environments; old fitting checkpoints are not mixed with the new method. CUDA execution and full cross-platform installation are not claimed as validated.

- Reject conflicting saved candidate identities; retain missing-score identities and targets in Docking+ADMET reports, and hash task outcomes used by analysis.
- Correct SMAA discrete rank quantiles at tied CDF boundaries (preference engine v2); fixed properties, scoring, scales and symmetric tie sharing are preserved. Existing analyses are not rewritten.
- Preserve training CSV decoding sidecars, support rare-class grouped partitions when the previous allocator fails, guard held-out selection after missing receipts, and recover interrupted training only after establishing that its worker stopped.
- Preserve signed numeric QSAR predictions in docking handoff, count score bins by their published half-open boundaries (distribution v2), and treat malformed ADMET cache records as local misses.
- Export completed CSV imports with named documents and their index, retain unknown scoring in imported HITS, refresh parameter catalogues, and close interrupted cache attempts even when reusing an earlier successful result.

## 0.5.1 — prepared 2026-11-30

- English application text throughout menus, validation errors, generated HTML reports, summaries, tooltips, ADMET tabs and Pareto/SMAA explanations.
- English Pareto criteria templates and parameter catalogue; legacy Russian headers, roles and directions remain accepted as input.
- Preserve user-authored names, notes, saved data and existing report files. Numerical analysis and selection rules are unchanged.

## 0.5.0 — development changes included in 0.5.1

- Optional ADMET-AI filtering before QSAR library screening: independent inclusive Bioavailability_Ma/DILI/ClinTox limits, full per-row property audit, reusable cache and a separate filtered CSV.
- Saved QSAR score distributions with continuous nonoverlapping bins; optional, confirmed docking handoff through the existing receptor/configuration workflow. Saved screenings can be reopened without inference.
- Preserve original library IDs, filter settings and provenance in result exports. Class labels retain the model's saved decision threshold independently of selection filters.
- Standardize terminal confirmation labels to y/n; full yes/no responses remain accepted.

- Disable the implicit one-hour QSAR timeout; allow explicit reuse of verified completed model families in a new training attempt without changing the interrupted attempt or evaluating the held-out test.

- Rotating ASCII molecule and one live QSAR status line; verbose backend output remains in logs.
- Random Forest search up to 2000 trees; nested selection of ECFP/radius-3/count/MACCS/RDKit2D feature sets with fold-local preprocessing.
- CatBoost/XGBoost/Chemprop classifiers and regressors plus SVC; grouped SVC calibration and explicit Chemprop internal validation.
- Streaming CSV screening without the former 64 MiB / 100000-row limits, disk-backed row audit, persistent model worker, global top-N and streaming ZIP export.

- Fix Windows sharing violations during QSAR progress updates: bounded atomic-write retries and nonfatal indicator failures; model/result writes remain mandatory.

- One installer for docking, ADMET and QSARtuna: interactive component selection, --qsar/--all options, upfront destination/profile checks and reuse of matching local environments.

- Binary QSAR classification with explicit labels, grouped stratified train/test and nested CV; class counts/proportions are saved.
- User-selected model pools: five upstream regressors and four classifiers, task-specific metrics, saved classifier screening and automatic row IDs for three-column CSV input.

- Optional QSARtuna 4.0.1 training in a separate pinned environment.
- Explicit activity endpoint/units, duplicate/censoring policies and per-row preparation audit.
- Fixed grouped nested validation for Random Forest/Ridge, comparison and committed choice before held-out test evaluation.
- Versioned saved-model bundles, separate trusted-model library screening, explicit threshold/top-N and CSV/JSON/ZIP outputs.
- CLI and terminal menu 18; regression values are not activity probabilities. No automatic docking/ADMET or train+test refit.
- No reference compounds, metabolism, custom ensemble, GUI or interactive HTML in this stage.

## 0.3.0 — prepared 2026-11-19

### Added

- Optional local ADMET after docking, or on saved DockScreen CSV reports, with
  isolated model execution, reusable predictions and per-row error reporting.
- ADMET columns and metric visibility controls in ordinary docking HTML reports;
  CSV retains every endpoint. Candidate dossiers include structures and properties.
- CSV-configured Pareto objectives and inclusive bounds, with reasons for exclusion.
- Optional preference-only SMAA-2 for all feasible complete candidates, including
  dominated rows: fixed desirability scales, Dirichlet weights, symmetric ties,
  rank acceptability and top-N fractions, seed and input provenance.
- Separate Pareto + SMAA and SMAA-only HTML summaries, CSV/JSON outputs and ZIP export.
- Import of saved docking CSVs without rerunning docking. Imported protocols are
  explicitly marked unknown; local ADMET does not trust old prediction columns.
- Readable dated document names and document indexes with hashes.
- Decorative rotating ASCII molecules above progress during ligand preparation,
  docking and ADMET; counters reflect completed work, with plain-log fallback.

### Changed

- Version 0.3.0; terminal menus and work panels are English.
- English and Russian main READMEs explain installation, workflows and interpretation.
- Editable global settings live in `settings/`; analysis settings stay with their run.
- `pyproject.toml` is the single dependency source; docking and ADMET use separate
  environments. Installation protects shared/linked environments.
- SMAA technical limit is 100,000 source rows. Scenario batching and memory guards
  remain applicable; the limit is not a performance guarantee.
- Default exploratory criteria: docking score <= -7 (minimize), DILI <= 0.5
  (minimize), ClinTox <= 0.5 (minimize), Bioavailability_Ma >= 0.5 (maximize),
  hERG <= 0.5 (minimize). Existing user criteria are preserved.

### Interpretation and scope

SMAA fractions describe sensitivity to sampled preferences with fixed predictions;
they are not probabilities of experimental success or clinical safety. Docking is
not measured activity. ADMET classifier scores are not percent bioavailability or
individual prediction accuracy. Reference compounds and prediction-error models
are outside this release. Model hashes record provenance, not a trusted signature:
only trusted locally installed model files should be used.

The GitHub source package contains no runtime, models, environments or user results.
Python and Python dependencies must still be installed.
