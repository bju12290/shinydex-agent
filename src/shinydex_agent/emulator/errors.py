class EmulatorError(RuntimeError):
    """Base emulator adapter error."""


class EmulatorConnectionError(EmulatorError):
    """Raised when the agent cannot reach the emulator bridge."""


class EmulatorCommandError(EmulatorError):
    """Raised when a bridge command fails."""
