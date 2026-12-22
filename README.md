<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="resources/logo/craniumpy_lockup_dark.svg">
    <img src="resources/logo/craniumpy_lockup_light.svg" alt="CraniumPy" width="420">
  </picture>
</p>

# CraniumPy

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.5634153.svg)](https://doi.org/10.5281/zenodo.5634153)

CraniumPy registers and analyzes craniofacial 3D scans (`.ply`, `.obj`, `.stl`) from photogrammetry: landmarks, registration, repair and clipping, then cranial measurements, forehead shape, asymmetry and a PDF/Excel report. It also compares a patient over time, measures custom points across many scans, averages shapes and analyzes cohorts.

Everything runs locally, as a desktop app or in the browser. Scans never leave the computer. The legacy PyQt5 version is on the `legacy-craniumpy` branch.

![Reconstruction](resources/CraniumPy_info.png)

* Automated landmarking (sellion, both tragi, optional subnasale), with doubtful points flagged for a check
* Rigid landmark-based registration with optional center-of-mass correction
* Protrusion removal (cap tips, folds, hair) with a preview before anything changes
* Mesh repair, clipping and resampling, with a scan quality score
* [Validated](http://dx.doi.org/10.1097/SCS.0000000000009448) cranial measurements: OFD, BPD, cephalic index, head circumference, volume
* Forehead morphology, frontal bossing angle, and cranial and facial asymmetry
* Non-rigid template fitting (NICP) for point-to-point correspondence between patients
* PDF report, Excel summary and de-identified cohort spreadsheets

## Download

Get the Windows or macOS app from the [releases page](https://github.com/T-AbdelAlim/CraniumPy/releases/latest). No Python needed.

* Windows: the .exe is unsigned, so SmartScreen may warn. Click "More info", then "Run anyway".
* macOS: the app is unsigned. Right-click it, choose "Open", then confirm. Pick the build for your Mac (Apple Silicon or Intel).

## Usage

1. Load a scan. `resources/test_mesh/test_mesh_holes.ply` is included to try it out. For a textured .obj, select the .obj, .mtl and image together.
2. Choose **Cranial Vault** or **Face & Forehead**.
3. Press **automated landmarking**, or Ctrl-click (Cmd on Mac) sellion, left tragus and right tragus. Ctrl- or Alt-drag a point to move it. Always check the points.
4. Press **align**. The clip preview shows what will be cut; the trim sphere can be adjusted.
5. Optionally **find protrusions** and remove them.
6. Press **preprocess mesh** (repair, clip, resample, center-of-mass correction), then look at the results under **Analysis**.
7. Optionally **fit template** (NICP) for correspondence with other patients.
8. Fill in the patient fields and **export analysis**.

Every measurement has a (?) explaining what it is and how it's computed.

**Saved results:** a `CP_{name}[_4][_CoM]/` folder next to the scan (a zip download in the browser), with the registered mesh and a `cranium/` and/or `face_and_forehead/` folder holding the meshes, figures, JSON report, Excel summary and PDF report.

**Cohorts:** an export can also add a row to a cohort spreadsheet. Each scan gets a cohort ID (`C00001`, ...) instead of the patient ID. The link between the two is kept in a separate `_id_mapping.xlsx` next to it: keep that file private, the cohort file is the one meant to share. In the browser this works with a folder on your computer (Chrome or Edge).

**Workspaces:**
* **Longitudinal**: compare up to 6 NICP-fitted timepoints of one patient, with distance heatmaps, measurement trends and a morph animation that can be exported as video.
* **Facial Anthropometrics**: define distances, angles, areas or regional asymmetry on a template, then measure them across many NICP-fitted scans and export to Excel.
* **Mean Shape**: average any set of meshes fitted to the same template.
* **Cohort**: filter, stratify, add derived metrics, run statistical tests, plot, and compute mean shapes from a cohort spreadsheet. A synthetic demo cohort is included.

## Running from source

Requires Python 3.11+ and Node.js 20+.

```
git clone https://github.com/T-AbdelAlim/CraniumPy.git
cd CraniumPy
powershell -ExecutionPolicy Bypass -File setup.ps1     # windows
bash setup.sh                                          # macos/linux
```

Then start the desktop app with `.venv\Scripts\python.exe -m desktop.app` (macOS/Linux: `.venv/bin/python -m desktop.app`), or the local web app with `python -m uvicorn api.main:app --port 8734` and open `http://127.0.0.1:8734`. Rebuild the frontend after changes with `npm --prefix frontend run build`.

**Browser version:** `python web/build_web.py`, then `python web/serve.py` and open `http://127.0.0.1:8765`. All processing runs in the browser tab, and the page is blocked from contacting any other address. The build needs the Pyodide release and wheels in `web/vendor/` (see `web/build_web.py`).

The Windows .exe is built with `desktop/craniumpy.spec`, the macOS app with `desktop/craniumpy_mac.spec` (see `.github/workflows/build-macos.yml`).

## Known issues

* Automated landmarking was trained and tested on pediatric trigonocephaly scans. Expect lower accuracy on other head shapes, adults, or scans with hair, caps or missing ears. Median errors on test scans were about 1.3 mm (subnasale) and 1.7-2.0 mm (tragi).
* Cranial measurements are validated for pediatric heads only.
* The forehead morphology measurements are reproducible but not yet validated against a clinical severity score. Their reference parabola is fitted to the patient's own forehead, so deviations are relative to that forehead.
* Per-side labels in forehead morphology and facial asymmetry currently read as the anatomical opposite. Magnitudes and overall indices are unaffected.
* Resampling uses quadric decimation, so vertex distribution differs from the original app.

## Citation

_Abdel-Alim et al. Sagittal Craniosynostosis: Comparing Surgical Techniques using 3D Photogrammetry. Plastic and Reconstructive Surgery, 2023. DOI: [10.1097/PRS.0000000000010441](http://dx.doi.org/10.1097/PRS.0000000000010441)_

_Abdel-Alim et al. Reliability and Agreement of Automated Head Measurements From 3-Dimensional Photogrammetry in Young Children. The Journal of Craniofacial Surgery 34(6):1629-1634, 2023. DOI: [10.1097/SCS.0000000000009448](http://dx.doi.org/10.1097/SCS.0000000000009448)_

```
Abdel-Alim, T. (2022). CraniumPy [Computer software]. https://doi.org/10.5281/zenodo.5634153
```

## License

CraniumPy is free software under the [GNU General Public License v3.0](LICENSE.md). The licenses of the libraries it ships with are in [frontend/public/licenses.txt](frontend/public/licenses.txt), also linked at the bottom of the app's left panel. Regenerate that file with `python scripts/third_party_licenses.py` after changing dependencies.

The shipped templates (`src/craniumpy_core/templates/`) were generated with [DINED Mannequin](https://dined.io.tudelft.nl/en/mannequin) (TU Delft), from the population "Dutch children, 0.5-7.0 years", and modified for CraniumPy. DINED is licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

## Notes on usage

**Research use only, not a medical device.** CraniumPy is not certified under the EU MDR, the FDA or any equivalent framework, and carries no CE mark. It is not intended for clinical diagnosis, treatment planning or other patient-care decisions.

## Author

Tareq Abdel-Alim | Departments of Radiology and Neurosurgery, Erasmus MC, Rotterdam, the Netherlands

Questions, suggestions or problems: t.abdelalim@erasmusmc.nl
