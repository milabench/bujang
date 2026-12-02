"""`bujang.instrumentation.logs` under its former name, for the scripts that import it"""

import sys

from .instrumentation import logs

sys.modules[__name__] = logs
