"""One folder per database: panoptic, project, datadb (data.db), media, vectors."""
import sys

from panoptic.core.databases import datadb
from panoptic.core.databases.datadb import models, system_properties

# `databases.data` is the former place of data.db's models. Plugins import it (`panoptic.plugin`
# promises that the older deep paths keep working), so the old names give the same modules.
sys.modules[f'{__name__}.data'] = datadb
sys.modules[f'{__name__}.data.models'] = models
sys.modules[f'{__name__}.data.system_properties'] = system_properties
del models, system_properties
