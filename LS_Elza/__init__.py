"""LS Elza package for LocalSunoDb.

This package is installed inside E:\\LocalSunoDb\\LS_Elza.
The host-facing compatibility modules remain at the LS repository root.
"""

LS_ELZA_PACKAGE_VERSION = "2.32"

from .version_labels import visible_elza_core_version

ELZA_CORE_VERSION = "1.20.0"
ELZA_CORE_VERSION_LABEL = visible_elza_core_version(ELZA_CORE_VERSION)
