"""Vision agent: photos of handwriting -> numbered lines. Spec: docs/backend-plan.md, part 3."""

from .schemas import Transcription


def read_images(images: list[bytes]) -> Transcription:
    """Transcribe one proof from one or more page images (PNG or JPEG bytes), in order."""
    raise NotImplementedError("vision agent not built yet")
