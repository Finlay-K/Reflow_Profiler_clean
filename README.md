# Reflow Profiler

Reflow Profiler compares a measured reflow profile with the thermal requirements of components on a printed circuit board. Developed for an MSc Artificial Intelligence project on reflow profiling in surface mount assembly.

## Running the application

Use Python 3.11 or later. From the project folder, install LangGraph and start the profiler.

```sh
python -m pip install -r requirements.txt
python run.py
```


If LangGraph is unavailable, the profiler runs the same calculations using Python’s standard library.

## Working with a known assembly

1. Enter the board details and upload the Bill of Materials (BoM). The importer accepts CSV, TSV, XLSX and XLSM files. For Excel files it reads the first worksheet. Excel files work best
2. Check the part numbers and enter the manufacturer’s thermal limits with a source reference, or use **Import reflow CSV**. The component library starts empty.
3. The profiler will automatically use every MPN with available information for it's calculations and recommendations. This can be manually changed.
4. Choose MPNs to include and click **Update profile**. Review the recommended weighting and any unresolved limits. Use the slider to set a weighting manually or prioritise a parameter and click **Recalibrate**.
5. Export the selected profile as a PDF.

The expected BoM headings are shown below. Only `MPN` (manufacturer part number) is really required.

```csv
Item,Stock,Description,Qty,Ref,Notes,MPN
```


## How the recommendation is selected

[workflow.py](reflow/agents/workflow.py) runs supplier research and SQLite retrieval in parallel. The weighting node uses those records to compare the measured 1.6 mm reference with a component-based profile.

Where applicable data are available, [weighting_agent.py](reflow/agents/weighting_agent.py) looks at 21 weightings at five percentage point intervals, and ranks candidates by the number of breached limits, then by the weighted deviation score including a penalty for moving away from the reference. Ties favour the reference. A 20/80 split means 20% reference and 80% component influence.

The resulting curve is a proposed thermal profile. It can still exceed component limits. The application does not generate oven zone settings, as this varies between physical products

- **Supplier search** uses a Mouser Search API key entered in the interface or set locally as `MOUSER_API_KEY`. Live searches send part numbers to Mouser. Check retrieved data against the manufacturer’s datasheet before approval.
- **PDF text extraction** requires `python -m pip install pypdf`. PDF report export works without this package.
- **OCR** requires Tesseract on the system PATH and `python -m pip install pytesseract Pillow PyMuPDF`.

## Local files

The application creates the SQLite component library, board records, decision log and CSV export under `data/`. These files are excluded from Git. The measured reference in `data/profiles/` is part of the application and must remain in place.
