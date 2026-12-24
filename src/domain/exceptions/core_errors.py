# Spec anchor: [[spec-phase4-c-visual-role-lifecycle]]
class DomainBaseError(Exception):
    """Clase base estricta para excepciones del dominio con tipado de mensaje."""

    def __init__(self, message: str, original_exception: Exception | None = None) -> None:
        super().__init__(message)
        self.message: str = message
        self.original_exception: Exception | None = original_exception


class HardwareDegradationError(DomainBaseError):
    """Se lanza cuando un subsistema físico (Micrófono, TTS, Cámara) falla localmente."""

    pass


class LLMInferenceError(DomainBaseError):
    """Se lanza cuando LM Studio agota el tiempo de espera o el modelo colapsa."""

    pass


class UnsupportedVisionModelError(LLMInferenceError):
    """El modelo configurado rechaza las entradas de imagen (visión)."""

    pass


class VectorStorageError(DomainBaseError):
    """Se lanza ante fallos de conexión, lectura o escritura en el espacio de Qdrant."""

    pass


class DataIncompleteError(DomainBaseError):
    """Se lanza cuando las precondiciones de un caso de uso no se cumplen."""

    pass


class PersistenceIntegrityError(DomainBaseError):
    """Estado durable corrupto o incoherente; aísla la ejecución afectada."""

    pass


class VisionReadinessError(LLMInferenceError):
    """Vision activation blocked by passive residency/budget precheck (SAD-18)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
