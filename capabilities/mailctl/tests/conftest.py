import sys
from pathlib import Path

sys.path.append(str(Path(__file__).parents[3]))
from testing_isolation import isolated_home  # noqa: E402, F401
