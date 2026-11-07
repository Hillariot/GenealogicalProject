"""Optional local artifact store: new directories and separate append-only corrections."""

from pathlib import Path

from genealogy_ocr.api import PageOutcome
from genealogy_ocr.contracts import RecognitionOutcome, TextCorrection
from genealogy_ocr.local import LocalStorage, safe_path


class LocalRecognitionStore:
    def __init__(self, root: Path):
        self.root = root.resolve()

    def save(self, outcome: RecognitionOutcome | PageOutcome) -> Path:
        model = PageOutcome if isinstance(outcome, PageOutcome) else RecognitionOutcome
        outcome = model.model_validate_json(outcome.model_dump_json())
        directory = safe_path(self.root, outcome.processing_id)
        directory.mkdir(parents=True, exist_ok=False)
        LocalStorage(directory).write("outcome.json", outcome.model_dump(mode="json"))
        return directory

    def load(self, processing_id: str) -> RecognitionOutcome | PageOutcome:
        # Validate IDs through the contract before accessing local storage.
        from pydantic import TypeAdapter

        from genealogy_ocr.local import Identifier

        processing_id = TypeAdapter(Identifier).validate_python(processing_id)
        data = LocalStorage(safe_path(self.root, processing_id)).read("outcome.json")
        model = PageOutcome if data.get("schema_version") == "1.0" else RecognitionOutcome
        outcome = model.model_validate(data)
        if outcome.processing_id != processing_id:
            raise ValueError("Stored processing ID differs from requested ID")
        return outcome

    def add_correction(self, correction: TextCorrection) -> Path:
        correction = TextCorrection.model_validate_json(correction.model_dump_json())
        outcome = self.load(correction.processing_id)
        attempt = next((a for a in outcome.attempts if a.attempt_id == correction.attempt_id), None)
        if attempt is None or attempt.result_sha256 != correction.based_on_result_sha256:
            raise ValueError("Correction must reference an exact immutable attempt result")
        directory = safe_path(
            self.root, f"{correction.processing_id}/corrections/{correction.correction_id}"
        )
        directory.mkdir(parents=True, exist_ok=False)
        LocalStorage(directory).write("correction.json", correction.model_dump(mode="json"))
        return directory
