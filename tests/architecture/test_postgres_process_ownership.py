"""Repository PostgreSQL services must not adopt external exec-probe children."""
from pathlib import Path

import yaml


def test_postgres_services_have_init():
    found = []
    services = yaml.safe_load(Path('docker-compose.yml').read_text())['services']
    for name, service in services.items():
        if service.get('image', '').startswith(('pgvector/', 'postgres:')):
            found.append(name)
            assert service.get('init') is True, name
    assert found
