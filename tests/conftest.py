import pytest

from it_helpdesk.config import Settings
from it_helpdesk.storage import initialize_databases


@pytest.fixture
def settings(tmp_path):
    initialize_databases(tmp_path)
    return Settings(
        _env_file=None,
        app_data_dir=tmp_path,
        embedding_backend="fake",
        app_demo_mode=True,
        reviewer_enabled=False,
    )
