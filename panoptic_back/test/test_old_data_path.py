"""Plugins written against `databases.data` must get the very same classes."""


def test_old_data_path_gives_the_datadb_modules():
    from panoptic.core.databases.data.models import Instance as OldInstance
    from panoptic.core.databases.data.system_properties import is_system as old_is_system
    from panoptic.core.databases.datadb.models import Instance
    from panoptic.core.databases.datadb.system_properties import is_system

    assert OldInstance is Instance
    assert old_is_system is is_system
