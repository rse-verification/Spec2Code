# Case Study: shutdown_algorithm

## Status

- The runner supports this case study when its required assets are installed.
- Included GUI template: `config/gui_templates/shutdown-algorithm-template.json`.
- The template references external input files; selecting it does not create or
  download the natural-language requirements, interface, or verification header.
  If these are absent, use **Use project files** with an existing/imported case study or
  install the required files below. GUI template runs report missing inputs
  before starting a pipeline job.

## Required Assets

Expected under `<SPEC2CODE_CASE_STUDIES_ROOT>/shutdown_algorithm`:

- `nlspec.txt`
- `shutdown_algorithm.is`
- `headers/shutdown_algorithm_ver.h`
- `headers/*.h` used by compile/verification

## Run

```bash
PYTHONPATH=src python -m spec2code.cli.run_pipeline --config config/gui_templates/shutdown-algorithm-template.json
```

The template defaults to mock model `test-llm-shutdown` for credential-free smoke runs.
