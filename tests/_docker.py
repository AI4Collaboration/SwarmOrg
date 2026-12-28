"""Gate live Docker and private-benchmark integration tests behind --docker."""
import os
import unittest

DOCKER_ENABLED = os.environ.get("SWARMORG_DOCKER_TESTS") == "1"
docker_test = unittest.skipUnless(
    DOCKER_ENABLED,
    "Docker integration test (run `python3.12 scripts/check-ci --docker`)",
)
