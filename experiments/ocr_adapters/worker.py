"""Compatibility import for the independently installed genealogy-ocr runtime."""

import sys
from importlib import import_module

_runtime = import_module("genealogy_ocr.engine_worker")
if __name__ == "__main__" and hasattr(_runtime, "main"):
    raise SystemExit(_runtime.main())
sys.modules[__name__] = _runtime
