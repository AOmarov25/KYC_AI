"""Docker-based ZeroClaw container lifecycle management."""

from __future__ import annotations

import structlog

log = structlog.get_logger(__name__)


class ContainerOrchestrator:
    """Create, start, stop, remove ZeroClaw Docker containers."""

    def __init__(
        self,
        *,
        image: str,
        network: str,
        litellm_url: str,
        mem_limit: str = "256m",
        cpu_limit: float = 0.25,
    ) -> None:
        import docker

        self._client = docker.from_env()
        self._image = image
        self._network = network
        self._litellm_url = litellm_url
        self._mem_limit = mem_limit
        self._cpu_limit = cpu_limit

    def create(
        self,
        *,
        user_tid: int,
        bot_token: str,
        api_key: str,
        model: str = "kus-ai-24b",
    ) -> str:
        """Launch a new ZeroClaw container. Return container ID."""
        name = f"zeroclaw-{user_tid}"
        environment = {
            "TELEGRAM_BOT_TOKEN": bot_token,
            "API_KEY": api_key,
            "PROVIDER": f"custom:{self._litellm_url}",
            "ZEROCLAW_MODEL": model,
        }

        container = self._client.containers.run(
            self._image,
            detach=True,
            name=name,
            environment=environment,
            mem_limit=self._mem_limit,
            nano_cpus=int(self._cpu_limit * 1e9),
            network=self._network,
            restart_policy={"Name": "unless-stopped"},
            user="65534",
        )
        log.info("zeroclaw_created", tid=user_tid, container_id=container.id)
        return container.id

    def stop(self, container_id: str) -> None:
        """Stop a running container."""
        container = self._client.containers.get(container_id)
        container.stop(timeout=10)
        log.info("zeroclaw_stopped", container_id=container_id)

    def start(self, container_id: str) -> None:
        """Start a stopped container."""
        container = self._client.containers.get(container_id)
        container.start()
        log.info("zeroclaw_started", container_id=container_id)

    def remove(self, container_id: str) -> None:
        """Force-remove a container and its volumes."""
        container = self._client.containers.get(container_id)
        container.remove(force=True, v=True)
        log.info("zeroclaw_removed", container_id=container_id)

    def get_status(self, container_id: str) -> str:
        """Return container status string, or 'not_found'."""
        import docker.errors

        try:
            container = self._client.containers.get(container_id)
            return container.status
        except docker.errors.NotFound:
            return "not_found"
