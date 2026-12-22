"""The data.db adapters (`panoptic_datadb.adapter`, `panoptic_datadb.adapter_writes`) bound to
the backend's API structs (`api_models`)."""
from panoptic_datadb import adapter as _adapter, adapter_writes as _adapter_writes

from panoptic.core.databases.datadb import api_models


class Adapter(_adapter.Adapter):
    models = api_models


class ApiWriter(_adapter_writes.ApiWriter):
    adapter_class = Adapter
