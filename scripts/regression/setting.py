import os
RULES = ["--rules", os.environ["CORE_TEST_RULES"]]
LEGACY = RULES[1] == "v0.1"
