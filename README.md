<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="resources/logo/craniumpy_lockup_dark.svg">
    <img src="resources/logo/craniumpy_lockup_light.svg" alt="CraniumPy" width="420">
  </picture>
</p>

# CraniumPy


  * [Description](#description)
  * [Download](#download)
  * [Usage](#usage)
    * [Getting started](#getting-started)
    * [Preprocessing and landmarks](#preprocessing-and-landmarks)
    * [Registration and clipping](#registration-and-clipping)
    * [Removing protrusions](#removing-protrusions)
    * [Non-rigid template fitting (NICP)](#non-rigid-template-fitting-nicp)
    * [Visualization](#visualization)
    * [Automated measurement extraction](#automated-measurement-extraction)
    * [Forehead morphology and frontal bossing](#forehead-morphology-and-frontal-bossing)
    * [Asymmetry calculation](#asymmetry-calculation)
    * [Mesh cleanup](#mesh-cleanup)
    * [Patient/visit metadata and reporting](#patientvisit-metadata-and-reporting)
    * [Cohort export and cohort IDs](#cohort-export-and-cohort-ids)
    * [Saving your results](#saving-your-results)
  * [Cohort analysis workspace](#cohort-analysis-workspace)
    * [Loading a cohort](#loading-a-cohort)
    * [Filtering and stratifying](#filtering-and-stratifying)
    * [Custom metrics](#custom-metrics)
    * [Mean shape](#mean-shape)
    * [Excel export](#excel-export)
    * [Demo cohort](#demo-cohort)
  * [Longitudinal workspace](#longitudinal-workspace)
  * [Facial Anthropometrics workspace](#facial-anthropometrics-workspace)
    * [Local asymmetry](#local-asymmetry)
  * [Mean Shape workspace](#mean-shape-workspace)
  * [Running it from source](#running-it-from-source)
  * [Known issues](#known-issues)
  * [Citation](#citation)
  * [Notes on usage](#notes-on-usage)
  * [Author](#author)


## Description
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.5634153.svg)](https://doi.org/10.5281/zenodo.5634153)

This repository is two things layered on top of each other:

* **CraniumPy** (`src/craniumpy_core`) - the dependency-light processing library: landmark-based registration, repair, clipping, resampling, non-rigid template fitting, and every measurement (cranial cephalometrics, forehead/frontal bossing morphology, facial asymmetry). No UI code lives here.
* **The application** (`api/`, `frontend/`, `desktop/`) - the web/desktop UI built on top of that library: the per-patient analysis workflow (Data / Preprocessing / Analysis workspaces), the reporting layer (per-patient PDF/Excel, cohort accumulation with center-local de-identification), and four further top-level workspaces - Longitudinal, Facial Anthropometrics, Mean Shape, and Cohort - for everything beyond a single patient's own analysis. This is what `desktop/craniumpy.spec` packages, and what the standalone `.exe`/`.app` is titled - both just "CraniumPy", the same name as the library.

CraniumPy registers and analyzes craniofacial 3D scans (`.ply`, `.obj`, `.stl`): landmark picking, registration, clipping, repair, and resampling, followed by cephalometric measurements, forehead/frontal-bossing shape analysis, or a facial asymmetry score - then reports all of it as a plain-language PDF and a per-patient/cohort Excel spreadsheet. Beyond a single patient, it also handles follow-up comparison over time, user-defined batch measurements, freeform mean-shape averaging, and cohort-level statistics - see [Usage](#usage) below for all of it.

Runs as a local web app or a standalone desktop app. The legacy PyQt5 version is on the `legacy-craniumpy` branch.

Current capabilities (rigid registration, see [Registration and clipping](#registration-and-clipping)):
* Automated landmarking: one click places sellion, both tragi and (for the 4th point) subnasale, whatever the position and orientation of the scan. Every point can still be dragged by hand, and doubtful ones are flagged for a check.
* Rigid, landmark-based registration, with an optional secondary frontal landmark (e.g. subnasale) for the displayed/saved mesh - picking a 4th landmark automatically switches to the matching shipped template.
* Finding and removing protrusions (cap tips, folds, hair) on the cranial vault, with a preview of every area before anything changes.
* Non-rigid template fitting (NICP) as an optional post-processing step, giving every processed patient the same mesh topology for downstream shape analysis - with a live preview while it fits.
* Template overlay comparison with center-of-gravity offset.
* Mesh repair ([PyMeshFix](https://pymeshfix.pyvista.org/)) and optional resampling to a target vertex count.
* [Validated](http://dx.doi.org/10.1097/SCS.0000000000009448) automated cranial measurements (OFD, BPD, cephalic index, occipitofrontal circumference, mesh volume).
* Forehead morphology and frontal bossing: a bossing angle (both targets) and, for the face, a fitted-parabola deviation profile, ridge protrusion/area, temporal hollowing, and a parabolic deviation index.
* Asymmetry scoring for both cranial and facial targets, with an in-viewer colour scale and a side-on companion figure in the saved report.
* Switching between Cranial Vault and Face & Forehead mid-session keeps your landmarks and alignment, and instantly restores whatever scene you'd already built for that target - nothing gets recomputed.
* Patient/visit metadata entry (including a diagnosis field with a craniosynostosis-subtype quick-pick), a plain-language PDF report, and a per-patient/cohort Excel export that tracks the settings each run actually used (center-of-mass correction, NICP template) alongside every measurement - see [Patient/visit metadata and reporting](#patientvisit-metadata-and-reporting). Checkboxes let you choose what to include (measurements/asymmetry/meshes) each time you export.
* A separate Cohort mode for exploring everything accumulated across patients: filtering/stratifying, user-defined derived metrics, real statistical tests, plots, and a 3D mean shape (with an inter-patient spread heatmap, a diff against a reference template, and mean measurements with a +/-1 SD spread ribbon) across whichever patients share the same NICP template - see [Cohort analysis workspace](#cohort-analysis-workspace).
* Three further top-level workspaces beyond a single patient's own analysis: [Longitudinal](#longitudinal-workspace) (follow-up comparison and morph animation across a patient's own timepoints), [Facial Anthropometrics](#facial-anthropometrics-workspace) (define custom point-to-point measurements and batch-extract them across many meshes), and a freeform [Mean Shape](#mean-shape-workspace) tool (average any picked set of same-template meshes, independent of a loaded cohort).

![Reconstruction](resources/CraniumPy_info.png)


## Download

The standalone Windows and macOS apps need no Python or dependencies. Get the latest build from the [releases page](https://github.com/T-AbdelAlim/CraniumPy/releases/latest).

* The Windows .exe is unsigned, so SmartScreen or your antivirus may flag it on first run. Click "More info" then "Run anyway".
* The macOS .app is unsigned/unnotarized, so Gatekeeper will refuse to open it normally. Right-click (or Ctrl-click) the app, choose "Open", then confirm in the dialog that appears. Only needed the first time. There are separate builds for Apple Silicon and Intel Macs, so pick the one matching your Mac.
* In the desktop app, "Save results" writes directly next to your original file via a native file picker (see [Saving your results](#saving-your-results)).

For other platforms, or to run from source, see [Running it from source](#running-it-from-source).


## Usage

### Getting started
Upload a mesh, pick 3 landmarks, hit "align", then "run pipeline". `resources/test_mesh/test_mesh_holes.ply` is included to try it out with. It has artificial holes punched into the surface, so you can see how the pipeline's repair step (part of "run pipeline") handles minor scan artifacts. It patches each hole based on the curvature of the surrounding mesh, rather than leaving a gap or capping it flat.

For a textured .obj, select the .obj, its .mtl, and the texture image together. Once a mesh is loaded, a wireframe toggle appears, and a texture toggle if it has a texture.

### Preprocessing and landmarks
Click 3 points on the mesh in this order: sellion, left tragus, right tragus, while holding **Ctrl** (**Cmd** on Mac). Ctrl- or Alt-drag a landmark to reposition it.

The sellion is the soft-tissue landmark at the deepest point of the nasal root depression, between the eyes. It approximates the skeletal landmark nasion, which sits underneath it and isn't directly visible on a surface scan. In the 3D photogrammetry literature the two are often used interchangeably, since only sellion is actually clickable on this kind of data.

Or press **"automated landmarking"** to have them placed for you. It finds the head in any position or orientation, fits the face and ears of a reference head to it, and then refines each point on the local surface shape. If the 4th landmark is ticked, the subnasale is filled in as well. Takes a few seconds per scan.

Always look at the result before pressing "align". A point the detector is unsure about gets a **"check: ..."** note in the panel (a weak local match, left and right tragus at clearly different distances from the sellion, a shallow nasal root, or an ambiguous head pose). Ctrl- or Alt-drag any point to correct it - the note disappears once you've moved it. **"reset"** removes the automatically placed points too, and is needed to run automated landmarking again once the mesh is aligned.

We tested this on scans that we annotated manually (randomly rotated and moved, cross-validated by patient). The median distance to the manual picks was about 1.3 mm for the subnasale and 1.7-2.0 mm for the tragi. Most larger errors are flagged, but not all of them, which is why the check above matters.

For cranial analysis, a checkbox unlocks a 4th, optional landmark (e.g. subnasale). It takes over the registration/clip/display frame for the mesh you see and save, while the actual measurements and the saved 2D figure always stay anchored on sellion. Picking (or clearing) this 4th landmark automatically switches the compare-against template to the matching shipped one - full-head with or without center-of-mass correction to match your own setting.

### Registration and clipping
Once your landmarks are picked, press **"align"**. This is purely the rigid landmark-triangle registration - fast, since nothing else happens yet: no repair, no clip, no center-of-mass correction. The viewer shows the aligned mesh.

**"adjust picks"** puts your landmarks back on screen, now on the aligned mesh instead of the raw scan - often an easier pose to judge a click against. **Ctrl- or Alt-drag** a marker to move it, then press "align" again to re-register with the adjustment. The app tracks the rigid transform "align" used, so a drag on the aligned mesh gets converted back to the raw scan's own coordinates before it's stored - "run pipeline" and the saved report always end up describing whatever you most recently adjusted, however many times you've adjusted and re-aligned.

After "align", the viewer also draws a **clip preview** on the aligned mesh: the boundary plane and trim spheres that "run pipeline" will cut with, for both regions at once - the selected one in red, the other in faint grey. Click the small disc on a region's boundary plane to select that region. The numbers are taken from the same constants the real clip uses, so the preview shows exactly what will be removed. Under **"adjust clipping sphere"**, sliders move the selected region's trim sphere (left/right, down/up, back/front) and resize it (50-150% of its default radius); press **"confirm sphere"** to clip with the adjusted sphere, or **"reset sphere"** to go back to the default. Only the trim sphere is adjustable - the landmark boundary plane is not.

**"reset"** goes back to the raw, unaligned mesh and clears every target's scene for this upload. Changing a landmark or the alt-frontal toggle invalidates the current alignment - you'll need to press "align" again before "run pipeline" unlocks.

You can always go back a step after "run pipeline" without losing your landmarks. **"back to clip step"** returns the selected target to the aligned mesh with its clip preview and trim-sphere controls, ready to clip again with a different sphere or settings. **"adjust picks"** does the same and then lets you move landmarks, and ticking the secondary frontal landmark after a run takes you back there too so the 4th point can be picked. If you change center-of-mass correction or resampling after a run, the panel says the result no longer matches your settings until you run the pipeline again.

Switching between **Cranial Vault** and **Face & Forehead** does not invalidate alignment: your landmarks carry over (a picked secondary frontal landmark is kept too, it's simply not used for the face), and a quick automatic re-registration keeps the preview accurate for whichever target you just switched to. If you'd already run the pipeline for that target earlier in the session with the same landmarks, the exact scene you left - mesh, template comparison, everything - comes back instantly instead of being recomputed. If you've moved a landmark since, that target starts again from the aligned mesh, since its old result no longer matches your picks. Switching to a target you haven't processed yet starts it from the aligned mesh, same as usual. The target can't be switched while a job is running.

**Very large scans** (more than 250,000 vertices) are shown as a light copy of about 150,000 vertices, which keeps the viewer and the landmark picking quick. The copy is only there to look at. "run pipeline" cuts the cranium or the face out of the original scan, so the exported mesh has the full resolution, however much of the scan was shoulders or background.

**"run pipeline"** is the actual committed step: repairs the mesh, clips it to the plane guided by your landmarks (cranial or facial, matching the target you picked - the clip plane itself isn't adjustable, only the trim sphere, see above), resamples if checked, and applies center-of-mass correction if checked - all in one go. The clip boundary is left open, not capped, since repair runs before clipping, so exported meshes may appear open at the cut. Every hole that lies mostly in the part you measure (above the cutting plane for the cranium, in front of it for the face) is filled, whatever its size. Other holes are only filled when small (up to about 30 cm around, so the gaps behind the ears too); larger openings such as an open neck, also one that runs up the back of the head, stay open, since filling those puts invented surface right where the head circumference is measured. Under the results, a small scan quality score shows how much of the measured part was really scanned (100 means nothing had to be filled in), with a note when an opening crosses the cutting plane and the volume may come out too low. Both are also in the report and the spreadsheet. Repair is the slow part. It starts in the background as soon as you press "align", so it's usually finished by the time you've checked the clip preview. It runs in a separate worker process, so the app stays responsive while it works. It's only done once per set of landmarks and target: later presses (different vertex count, toggling center-of-mass correction, going back to the clip step, switching back to a target you already ran) reuse the already-repaired mesh.

"Center-of-mass correction" nudges the head forward/back to compensate for imprecise landmark clicking. It only ever moves the head along its depth axis, never sideways or vertically, and, when the optional 4th landmark is used, the same correction is always derived from the sellion plane so both the sellion measurements and the displayed mesh stay consistent with each other. Recommended for most use-cases, and tracked in every exported report (see [Patient/visit metadata and reporting](#patientvisit-metadata-and-reporting)) so a reader always knows whether it was on.

* **Off**: registration is just the landmark-triangle alignment. The mesh is translated so the centroid of the 3 clicked landmarks lands on the reference frame's origin, nothing more.
* **On** (default): same alignment, plus a single depth-only translation on top, from that initial anchor to the centroid of the head-circumference slice, so the final position reflects the whole head's shape, not just 3 clicked points, giving more consistent comparisons across scans/raters. See [the validation paper](https://journals.lww.com/jcraniofacialsurgery/fulltext/10.1097/scs.0000000000009448~reliability-and-agreement-of-automated-head-measurements) for the full method and reliability data.

### Removing protrusions
Cap tips, folds and tufts of hair used to be cut off by hand in Meshmixer. After "align", press **"find protrusions"** to look for them. It takes about 10 seconds and only searches the cranial vault, above the ears and eyebrows. Every area it finds is coloured on the mesh and listed with its position, height and size:

* **Red** areas will be removed. Sharp bumps are red by default.
* **Yellow** areas are found but kept. Wide, smooth bulges start out yellow, since hair under a cap can't be told apart from real skull shape by geometry alone. Check these yourself.

Click an area (or its checkbox) to switch it. Missed something, or nothing found? Press **"manual area selection"** and **Ctrl-click** the head to mark an area yourself. The slider sets its radius (2-15 mm); mark a larger area with several clicks next to each other. **"remove selected"** pulls the red areas back onto the smooth head surface around them, so no hole is left, and aligns the mesh again with the same landmarks. **"undo removal"** puts the original scan back, **"keep everything"** closes the list without changing anything. Your original file is never changed, and the removed areas are listed in the saved report (`protrusions_removed`).

We compared it with scans that were cleaned by hand, using patients that weren't used to develop it. A spot of more than 3 mm difference with the manual result was left on 16% of the scans, against 62% without cleaning. Most of what's left are wide bulges, very large cap tufts and incomplete scans. A warning is shown when part of the vault is missing.

### Non-rigid template fitting (NICP)
After "run pipeline" has produced a result, an optional "fit template" step deforms a shipped (or your own custom) template mesh onto the patient's clipped surface using non-rigid iterative closest point. The fitted mesh has the template's own vertex count and connectivity, so every patient fit against the same template ends up with point-to-point correspondence - the prerequisite for cohort-level shape analysis (statistical shape models, dense deformation fields) rather than just the scalar measurements below.

Fitting is deliberately independent of the rest of the analysis: it never touches the reported craniometrics, forehead metrics, or asymmetry index, since a template-deformed mesh describes the template's shape approximating this patient, not the patient's own anatomy those numbers are about. It only ever adds one extra mesh file (`..._N.ply`) alongside the normal result. A live preview shows the fit converging while it runs; the stiffness schedule and correspondence-rejection distance are adjustable in the Preprocessing panel for advanced use, with sensible defaults otherwise. Whether NICP ran, and which template it used, is recorded in every exported report - see [Patient/visit metadata and reporting](#patientvisit-metadata-and-reporting).

### Visualization
After analysis, "Visualization" lets you show either the metrics/asymmetry view or a template comparison over the result mesh, never both at once, since they'd occupy the same space on the viewer.

**Cranial Vault** - **Cranial Measurements** (default): draws the HC circumference ring (red), BPD span (blue), and OFD span (green) on the mesh, the same colours as the saved 2D figure, plus the frontal bossing construction (sellion, the forehead point at the same slice height as the HC ring, and the horizontal reference the angle was measured against). A toggle switches to **Cranial Asymmetry** - see below. The mesh goes semi-transparent while these are showing so a line running along the far side stays visible, and a panel over the viewer shows the numeric values.

**Face & Forehead** - **Forehead Morphology** (default): the fitted-parabola contour, frontal-angle construction, and ridge/temporal region overlays, plus the same frontal bossing construction as above. A toggle switches to **Facial Asymmetry** - see below.

**Asymmetry** (either target): tints the mesh with the same blue(dented in)/white/red(protruding out) heatmap as the saved 2D figure, with a colour scale bar over the viewer. The saved report additionally includes a second, side-on companion figure of the same heatmap.

Every measurement and graph in the Analysis panel has a hover (?) icon explaining what it is and how it's derived - the forehead-morphology profile graphs additionally shade the ridge/temple windows each number above is actually computed from, and show a dashed reference curve for the fitted-parabola comparison every deviation-based number is measured against (see [Forehead morphology and frontal bossing](#forehead-morphology-and-frontal-bossing)).

**Template alignment**: displays a semi-transparent reference template over the result, with axes and center-of-gravity markers for both meshes. Hidden automatically once a NICP fit exists, since the fitted mesh is the more informative comparison at that point.

The "Compare against" dropdown selects a shipped template or a custom file, always shown exactly as stored on disk (no live clipping to match your own mesh). Shipped templates: a clipped cranium reference (with and without center-of-mass correction), a subnasale-landmark full-head reference (with and without center-of-mass correction), and a face reference. The default selection matches your own settings automatically: the subnasale full-head reference if you used the secondary frontal landmark, the clipped cranium reference otherwise, both picking the center-of-mass variant to match your own "center-of-mass correction" checkbox - and re-picked automatically if you change either setting after the fact. In the desktop app, custom template paths are remembered per target (cranial/facial). In the web app, they are not.

### Automated measurement extraction
From a cranially-registered mesh:
* Occipitofrontal diameter (OFD)
* Biparietal diameter (BPD)
* Cephalic index (CI)
* Occipitofrontal circumference (OFC)
* Mesh volume above the landmark plane

![Hcvalidation](resources/hcvalidation.jpg)

Validated for pediatric heads only. Hard-coded sanity bounds apply (see `src/craniumpy_core/craniometrics.py`).

### Forehead morphology and frontal bossing
The frontal bossing angle is computed for both targets, the forehead contour analysis for Face & Forehead only. Both use the same head-circumference slice height a cranial run on the same patient would use (reconstructed in the facial frame when needed, so the two always describe the same physical plane):

* **Frontal bossing angle** - the angle, in the sagittal plane through sellion, between horizontal and the vector to the forehead point at the same slice height used for the head-circumference measurement, so the two numbers are read off a matching physical plane. A smaller angle reads as a more prominent, forward-projecting forehead; larger reads as flatter/receding. Computed once, at the same stage as the cranial measurements, and carried into whichever frame is displayed (including a secondary frontal landmark's frame) without being re-derived, so the drawn construction never disagrees with the reported number.
* **Forehead contour analysis** - a parabola robustly fitted to the lateral portions ("shoulders") of the 2D forehead contour - specifically fit to this patient's own contour, not to a healthy-head template - from which a frontal angle, forehead width, midline curvature concentration, midline ridge protrusion/area (signed: positive means the center sticks out past the parabola, negative means it falls short of it), per-side temporal hollowing and maximum temporal depth, and an overall parabolic deviation index are derived. Because the reference parabola comes from this same forehead's own flanks rather than a population norm, deviation from it is best read as "how localized to the center this is relative to the rest of this forehead," not "how abnormal this forehead is" outright - see [Known issues](#known-issues). See `src/craniumpy_core/metopic.py` for the closed-form definitions.

These forehead metrics are new, reproducible definitions with a reference implementation, not yet validated against a clinical severity score - see [Known issues](#known-issues).

### Asymmetry calculation
Mirrors a registered mesh across the midline and measures per-vertex distance to the mirrored surface, producing a heatmap (mm) and a mean asymmetry index - computed the same way for both targets (a cranial asymmetry index, shown top-down, and a facial asymmetry index, shown frontally). The viewer shows a colour scale bar alongside the heatmap; the saved figures have their own, plus a second, side-on companion figure.

The heatmap and the index describe opposite halves by default, a quirk carried over from the original algorithm (see `src/craniumpy_core/asymmetry.py`).

For the asymmetry of one region of the face, see [Local asymmetry](#local-asymmetry).

### Mesh cleanup
Resampling to a target vertex count (optional, default 10000) is one part of what "run pipeline" does - see [Registration and clipping](#registration-and-clipping) above for the rest (repair, clip, center-of-mass correction). The measurement algorithm was validated at 10000 vertices.

### Patient/visit metadata and reporting
A form in the sidebar collects patient/visit fields before you export: patient ID, diagnosis, sex, imaging date, age at imaging, imaging timing, treatment, age at surgery, and one free-text variable - all optional, left blank if not filled in. Diagnosis is a plain text field by default (type anything - useful beyond craniosynostosis), with a quick-pick dropdown alongside it for the common craniosynostosis subtypes, "Syndromic" (which prompts you to type the syndrome name right after), and "Unknown". Imaging timing is either "pre-op" or "post-op" with a free-text follow-up label you fill in (e.g. "6mo", "1y") - stored as one column (`pre-op`, `post_op_6mo`, ...) so a cohort spreadsheet can filter/stratify on it directly, see [Cohort analysis workspace](#cohort-analysis-workspace). File name and path are captured automatically from whatever you loaded.

Three checkboxes above "export analysis" - **measurements**, **asymmetry**, **meshes** - choose what actually gets written, all ticked by default. Unticking one leaves that section out of the report/PDF/spreadsheet entirely (not just hidden), or skips the mesh files.

Exporting analysis produces, alongside the meshes (whichever of these are ticked above):
* A machine-readable **JSON report**, with the registered landmarks, every computed measurement, and a `settings` block recording exactly what this run used - target, landmark count, center-of-mass correction, and whether/which NICP template was fit.
* A **per-patient Excel spreadsheet** (`..._summary_cranial.xlsx` or `..._summary_frontal.xlsx`), one formatted row: the patient/visit fields, the same settings as the JSON report (as readable yes/no and template-name columns, not a dumped settings blob), and every measurement - numeric columns are real numbers (so Excel can sort/filter/average them directly), laid out as a proper Excel table with a frozen, filterable header.
* A multi-page **PDF report** (`..._report_cranial.pdf` or `..._report_frontal.pdf`), vector-based so figures and text stay sharp at any zoom, pairing each measurement with a one-line plain-language explanation, asymmetry always last regardless of target - meant to be printed and handed to parents during a visit.

The report/summary/PDF filenames end in `_cranial` or `_frontal` depending on which target you ran, so exporting both for the same patient doesn't overwrite one with the other.

### Cohort export and cohort IDs
Desktop app only. Alongside the per-patient files, you can point "export analysis" at a cohort Excel file to accumulate rows across sessions, meant to eventually be **shared across centers** for pooled analysis. Re-exporting the same source file updates its existing row instead of duplicating it.

Every distinct file exported into a cohort file is assigned a short, sequential **cohort ID** (`C00001`, `C00002`, ...), stable across re-exports of the same file. The cohort spreadsheet carries this ID instead of the patient ID you typed into the metadata form - that locally meaningful identifier (an MRN, a local study number) never leaves this file. The mapping between cohort ID and patient ID is written to a **separate, local-only file** next to the cohort spreadsheet (`{cohort file}_id_mapping.xlsx`) - only that companion file should be treated as sensitive and kept off anything you share onward; the cohort file itself is the one meant to travel.

### Saving your results
Desktop app: "Save results" writes a `CP_{name}[_4][_CoM]/` folder next to the original file. At its top level is the registered mesh (`_rg.ply`) with its landmark record (the picked landmarks in the scan's own coordinates, and registered in the frame of whichever region was saved last); below it, a `cranium/` and a `face_and_forehead/` subfolder each hold that region's `meshes/` (the final mesh, plus the NICP-fitted mesh if you used "fit template") and `analysis/` (JSON report, measurement figures, per-patient Excel summary and PDF report), so exporting both regions of the same scan keeps both. `_4` is appended when the secondary frontal landmark was used and `_CoM` when center-of-mass correction was on, so runs with different settings land in different folders instead of overwriting each other.

Web app: the same folder is downloaded as a zip. Cohort accumulation (see above) is desktop-only - a browser download is a one-shot file with nowhere persistent to append a second export to.

Filenames are shortened: a dotted sub-segment (e.g. `1016510_20210730.000112_edited`) is truncated at the first dot (`1016510_20210730_edited`). The original filename is preserved in the report.


## Cohort analysis workspace

A second top-level mode ("Cohort", next to "Patients" in the sidebar) for looking back at everything patient exports have accumulated into a cohort spreadsheet, instead of it just sitting on disk (see [Cohort export and cohort IDs](#cohort-export-and-cohort-ids)). Load one (or the shipped demo cohort) and it's laid out as its own set of sub-tabs: Overview, Table, Custom metrics, Stratify & compare, Plots, and Mean shape - all reading from the same loaded/filtered data, so a derived metric added in Custom metrics is immediately usable in Stratify or Plots.

### Loading a cohort
"load cohort file..." opens a real file picker in the desktop app, or a browser upload in the web app. "load demo cohort" loads a shipped, synthetic 150-patient cohort - see [Demo cohort](#demo-cohort) below. Loading a different file resets every filter, derived metric, and tab back to a clean state.

### Filtering and stratifying
A filter bar sits above every tab, so a filter set once stays in effect across all of them: categorical columns get a checkbox per distinct value, numeric columns get a min/max range. This is what makes "pre-op only", "compare pre-op vs post-op within one treatment group", or "age at imaging between 2 and 3" possible - filter down first, then stratify or compute a mean shape on whatever's left.

The **Stratify & compare** tab picks a numeric metric plus a column to group by (categorical as-is, or a numeric column split into equal-width bins), and shows per-group descriptive stats (n, mean, median, SD, IQR) and a box plot instantly, client-side. "run statistical test" sends the grouped values to the backend for a real `scipy.stats` test - Welch's t-test alongside Mann-Whitney U for 2 groups, one-way ANOVA alongside Kruskal-Wallis H for 3+, always a parametric and a rank-based result together, each with a one-line explanation of why it was picked and a link to the real scipy documentation for the exact assumptions/formula. Which test's assumptions actually hold for your data - sample size, distribution shape, independence between observations - is picked automatically from the group count alone, not verified against the data itself; check that yourself before drawing conclusions from the result.

### Custom metrics
A name + formula box (e.g. `cephalic_index / age_imaging`) adds a derived column usable everywhere else in the workspace, evaluated by a small, deliberately restricted arithmetic parser (numbers, `+-*/()`, column names) rather than `eval` - a formula can't do anything but arithmetic on existing columns.

### Mean shape
Groups loaded rows by `nicp_template` (only rows with a real NICP-fitted mesh path are eligible - see [Non-rigid template fitting (NICP)](#non-rigid-template-fitting-nicp)), computes the vertex-by-vertex average shape across the picked group, and shows it in its own 3D viewer with four interchangeable views:

* **Spread** - per-vertex mean distance (mm) from that vertex's own average position across the group, a white-to-blue heatmap. This is inter-patient shape spread, not a per-patient asymmetry measure.
* **Vs reference template** - signed per-vertex distance of the mean shape from a chosen shipped template, along the template's own surface normal - red where the mean shape sits outward of the reference, blue where it sits inward. The reference has to be the exact template the group was fit to (defaulted automatically); a mismatched one fails with a clear error rather than silently comparing the wrong points.
* **Measurements** - the same craniometrics/asymmetry/forehead-morphology suite the Patients workspace computes for one patient, run instead on the group's averaged mean shape - numbers here describe the average shape, not any real patient. A "show +/-1 SD spread ribbon on mesh" toggle overlays a real 3D ribbon on the HC ring, the metopic contour, or the sagittal profile (whichever applies to the target), showing how much each of those varies patient to patient across the group - computed by re-measuring every individual patient's own mesh and averaging, not from the mean shape's own surface, which has no spread of its own to show.
* **Sagittal profile** - the same sagittal +/-1 SD spread, shown as a 2D forehead-to-vertex depth chart instead of a 3D ribbon.

The mean mesh downloads as a `.ply` named after whatever filters (or template group, if none are active) produced it, e.g. `trigonocephaly_pre-op_surgical_mean.ply`.

### Excel export
Any stratified comparison (descriptive stats + test result) exports as a formatted `.xlsx` - colored header, banded rows, a frozen filterable header row, auto-detected numeric columns - the same formatted-export endpoint the mean-shape workflow's own file downloads reuse.

### Demo cohort
`scripts/generate_demo_cohort.py` generates the shipped `src/craniumpy_core/demo_cohort/` - 150 synthetic patients split across two NICP template groups (a cranial and a facial reference), with clinically-informed, diagnosis-correlated parameter ranges (cephalic index, frontal/metopic angle, asymmetry) so a stratified comparison in the demo actually shows something rather than pure noise. Not run at app startup - regenerate it manually if you want to change the synthetic parameters.


## Longitudinal workspace

Follow-up comparison across one patient's own timepoints - stage up to 6 already-NICP-fitted meshes (from the Preprocessing panel, or drag-and-dropped straight in) into numbered slots, then switch between two sub-tabs:

* **Compare** - any two staged timepoints side by side, with a per-vertex correspondence distance heatmap between them (meaningful because both were fit to the same template, so vertex *i* on one mesh is the same anatomical point on the other).
* **3D Morphing** - the same pair interpolated into a continuous animated morph, with a scrubbable timeline and adjustable playback speed. Exportable as a video, and viewable fullscreen.

Purely a viewer over meshes you've already processed elsewhere - it doesn't run registration or measurements itself. Staging from the Preprocessing panel stores a copy of the fitted mesh, so re-running, re-fitting, switching target, or opening the next patient in the Per patient workspace afterwards never changes or empties a staged timepoint.

## Facial Anthropometrics workspace

Define your own point-to-point measurements - linear (straight or shortest-distance-along-the-surface), angular, an enclosed surface area, or the asymmetry of an outlined region - by ctrl-clicking landmarks directly on a template mesh, the same picking interaction the Per-patient workspace uses. Once a measurement set is defined, batch-extract it across as many already-NICP-registered patient meshes as you like (pick files/folders, or drag-and-drop), with a per-mesh review step to correct any landmark before the values are finalized, then export everything to a single Excel workbook (one row per mesh, units on every column, plus a legend sheet). Measurements you already defined can be hidden on the template to keep it clear for the next one - they are still measured.

### Local asymmetry
Outline a region on the patient's right or left half of the face, and its asymmetry is compared with that whole half. Distances are to the aligned mirror image of the face, averaged over the surface and without direction, so outward and inward differences add up. The mean asymmetry is on the measurements sheet; the rest is on an asymmetry sheet of its own:

* **Mean asymmetry** (mm) - the average distance between the region and its mirror image.
* **Size-normalised asymmetry** (%) - the mean asymmetry divided by the size of the face (the square root of that half's surface area). The same shape gives the same value at any size, for comparing ages or following a child during growth.
* **Area** (%) - how much of that half's surface the region covers.
* **Share** (%) - how much of that half's total asymmetry lies in the region.
* **Asymmetry index** (no unit) - the region's mean asymmetry divided by that of the half. 1 is as asymmetric as the half on average, 2 is twice as much. It tells where the asymmetry is, not how large it is.
* **Right/left half** (mm and size-normalised %) - the same mean asymmetry over the whole half, as the reference for its regions.

The size-normalised values only compare between meshes that cover the same part of the face. The exported heatmaps do show direction: red lies further out than the mirror image, blue further in.

## Mean Shape workspace

A freeform mean-shape tool, independent of any loaded cohort: add any set of meshes you know are already NICP-fitted to the same template (drag-and-drop, one at a time or several at once, or the same file/folder pickers Facial Anthropometrics uses), and it averages them into a single mean shape with a per-vertex spread heatmap. A mesh whose topology or vertex count doesn't match the rest of the group is automatically excluded and reported, never silently dropped or aborting the whole batch. For the same computation scoped to a *loaded cohort's* filtered/stratified rows instead of a freeform pick, see [Mean shape](#mean-shape) under the Cohort workspace above.


## Running it from source

Requires Python 3.11+ (tested on 3.14) and Node.js 20+.

Quick setup - creates `.venv`, installs the pinned dependencies from `requirements.txt`, and builds the frontend:
```
git clone https://github.com/T-AbdelAlim/CraniumPy.git
cd CraniumPy
powershell -ExecutionPolicy Bypass -File setup.ps1     # windows
bash setup.sh                                          # macos/linux
```
then run the desktop app with `.venv\Scripts\python.exe -m desktop.app` (macOS/Linux: `.venv/bin/python -m desktop.app`).

Or by hand:
```
python -m venv .venv
.venv\Scripts\Activate.ps1      # windows/powershell. bash: source .venv/Scripts/activate. mac/linux: source .venv/bin/activate
pip install -r requirements.txt -e .
```

The frontend is a Vite/React project under `frontend/` - build it once (requires Node.js) before running either the web app or the desktop app, since both serve the built output, not the source:
```
npm --prefix frontend ci
npm --prefix frontend run build
```
Re-run `npm --prefix frontend run build` after any frontend source change. For live iteration with hot reload instead, run `npm run dev` inside `frontend/` alongside a running backend (see below) - Vite's dev server proxies `/api/*` to it.

Web app:
```
python -m uvicorn api.main:app --port 8734
```
Open `http://127.0.0.1:8734`.

Desktop app:
```
pip install -e ".[desktop]"
python -m desktop.app
```

The standalone Windows .exe is built from this same code via `desktop/craniumpy.spec` and PyInstaller (run `npm run build` in `frontend/` first - the spec bundles `frontend/dist`, not the source tree). The macOS .app is built via `desktop/craniumpy_mac.spec`, same command, run on an actual Mac (PyInstaller can't cross-compile, see `.github/workflows/build-macos.yml` for the CI build, which builds the frontend first automatically).


## Known issues

* Mesh volume requires a watertight mesh. Since the final mesh is intentionally left open at the clip boundary, volume is computed from a temporary capped copy. It reports 0 if that copy cannot be made watertight.
* Resampling uses quadric decimation, not Voronoi/ACVD clustering (see `DEPENDENCIES.md`). Vertex distribution differs from the original app.
* Automated landmarking is trained and tested on pediatric trigonocephaly scans only. Expect lower accuracy on other head shapes, adults, or scans with hair, caps or missing ears, and always check the points before aligning. The tragi are the least precise of the four.
* Every per-side ("left"/"right") label in the forehead-morphology and facial-asymmetry output follows the sign of the frame's own x-axis as implemented (x<0 = left) - the shipped reference triangle places the left tragus at *positive* x, so these labels currently read as the anatomical opposite of what they say. Magnitudes and the overall indices are unaffected; only which side a per-side number is attributed to. Worth fixing in code - flagged here so it isn't silently relied on until then.
* The forehead-morphology measurements (frontal angle, ridge protrusion/area, temporal hollowing, parabolic deviation index) are reproducible, closed-form definitions with a reference implementation, but have not yet been validated against a clinical severity score or an independent measurement of the same quantity - treat them as internally comparable, not yet clinically interpretable.
* The "ideal parabola" every forehead deviation-based number is measured against is fit to this same patient's own forehead (the lateral "shoulders", specifically), not to a healthy-population reference - see [Forehead morphology and frontal bossing](#forehead-morphology-and-frontal-bossing). That makes every one of those numbers self-referential: if the condition being measured also affects the shoulders the parabola is fit to, not just the center, the reference inherits that distortion too, and the reported deviation understates it. How much that matters for any given condition - i.e. how confined it actually stays to the center - isn't something this app can answer without real scans to check against.

## Citation
Kindly consider citing the software if it supports your research:

**Initial Publication:**

_Abdel-Alim et al. Sagittal Craniosynostosis: Comparing Surgical Techniques using 3D Photogrammetry. Plastic and Reconstructive Surgery ():10.1097/PRS.0000000000010441, March 22, 2023. | DOI: [10.1097/PRS.0000000000010441](http://dx.doi.org/10.1097/PRS.0000000000010441)_

**Validation Study:**

_Abdel-Alim et al. Reliability and Agreement of Automated Head Measurements From 3-Dimensional Photogrammetry in Young Children. The Journal of Craniofacial Surgery 34(6):p 1629-1634, September 2023. | DOI: [10.1097/SCS.0000000000009448](http://dx.doi.org/10.1097/SCS.0000000000009448)_

**Github Repository:**
```
Abdel-Alim, T. (2022). CraniumPy [Computer software]. https://doi.org/10.5281/zenodo.5634153
```

## Notes on usage:
**Research use only - not a medical device.** CraniumPy has not been assessed or certified under the EU Medical Device Regulation (MDR), the FDA, or any equivalent regulatory framework, and carries no CE mark. It is intended for research use, not for clinical diagnosis, treatment planning, or any other patient-care decision. Several of its measurements are new, reproducible reference implementations that have not yet been validated against a clinical severity score or independent ground truth.


## Author
Tareq Abdel-Alim | Departments of Radiology and Neurosurgery, Erasmus MC, Rotterdam, the Netherlands

If you have any questions, suggestions, or problems do not hesitate to contact me:
t.abdelalim@erasmusmc.nl
