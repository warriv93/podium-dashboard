import os
import tempfile

os.environ["PODIUM_HUMAN"] = os.path.join(tempfile.mkdtemp(prefix="podium-tests-"), "human.json")
