import os
import tempfile

os.environ.setdefault("PODIUM_HUMAN", os.path.join(tempfile.mkdtemp(prefix="podium-tests-"), "human.json"))
