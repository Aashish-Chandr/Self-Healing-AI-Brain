"""
Kubernetes tools for the self-healing agent.
"""
import logging
import os
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

K8S_NAMESPACE = os.getenv("K8S_NAMESPACE", "ml-platform")


def _get_k8s_client():
    """Get Kubernetes API client, handling both in-cluster and local configs."""
    from kubernetes import client, config

    try:
        config.load_incluster_config()
        logger.debug("Using in-cluster Kubernetes config")
    except Exception:
        try:
            config.load_kube_config()
            logger.debug("Using local kubeconfig")
        except Exception as e:
            raise RuntimeError(f"Cannot load Kubernetes config: {e}")

    return client


def get_kubernetes_status(namespace: str = K8S_NAMESPACE) -> dict[str, Any]:
    """
    Get Kubernetes cluster status for the ML platform namespace.

    Args:
        namespace: Kubernetes namespace to inspect

    Returns:
        Dictionary with deployment health, pod statuses, and recent events
    """
    result = {
        "namespace": namespace,
        "timestamp": datetime.utcnow().isoformat(),
        "deployments": [],
        "pods": [],
        "events": [],
        "summary": {},
        "error": None,
    }

    try:
        k8s = _get_k8s_client()
        apps_v1 = k8s.AppsV1Api()
        core_v1 = k8s.CoreV1Api()

        # Deployments
        deployments = apps_v1.list_namespaced_deployment(namespace=namespace)
        for dep in deployments.items:
            dep_info = {
                "name": dep.metadata.name,
                "desired_replicas": dep.spec.replicas,
                "ready_replicas": dep.status.ready_replicas or 0,
                "available_replicas": dep.status.available_replicas or 0,
                "updated_replicas": dep.status.updated_replicas or 0,
                "health": "healthy" if (
                    dep.status.ready_replicas == dep.spec.replicas
                    and dep.spec.replicas > 0
                ) else "degraded",
            }
            result["deployments"].append(dep_info)

        # Pods
        pods = core_v1.list_namespaced_pod(namespace=namespace)
        crash_loop_pods = []
        pending_pods = []

        for pod in pods.items:
            pod_info = {
                "name": pod.metadata.name,
                "phase": pod.status.phase,
                "ready": all(
                    c.ready for c in (pod.status.container_statuses or [])
                ),
                "restart_count": sum(
                    c.restart_count for c in (pod.status.container_statuses or [])
                ),
                "node": pod.spec.node_name,
            }

            # Check for CrashLoopBackOff
            for cs in (pod.status.container_statuses or []):
                if cs.state.waiting and cs.state.waiting.reason == "CrashLoopBackOff":
                    pod_info["status"] = "CrashLoopBackOff"
                    crash_loop_pods.append(pod.metadata.name)
                    break
            else:
                pod_info["status"] = pod.status.phase or "Unknown"

            if pod.status.phase == "Pending":
                pending_pods.append(pod.metadata.name)

            result["pods"].append(pod_info)

        # Recent events (last 20)
        events = core_v1.list_namespaced_event(
            namespace=namespace,
            field_selector="type=Warning",
        )
        for event in sorted(
            events.items,
            key=lambda e: e.last_timestamp or datetime.min,
            reverse=True,
        )[:20]:
            result["events"].append({
                "type": event.type,
                "reason": event.reason,
                "message": event.message,
                "object": f"{event.involved_object.kind}/{event.involved_object.name}",
                "count": event.count,
                "last_seen": event.last_timestamp.isoformat() if event.last_timestamp else None,
            })

        # Summary
        result["summary"] = {
            "total_deployments": len(result["deployments"]),
            "healthy_deployments": sum(1 for d in result["deployments"] if d["health"] == "healthy"),
            "total_pods": len(result["pods"]),
            "running_pods": sum(1 for p in result["pods"] if p["phase"] == "Running"),
            "crash_loop_pods": crash_loop_pods,
            "pending_pods": pending_pods,
            "overall_health": "healthy" if not crash_loop_pods and not pending_pods else "degraded",
        }

        logger.info(
            f"K8s status for {namespace}: "
            f"{result['summary']['healthy_deployments']}/{result['summary']['total_deployments']} "
            f"deployments healthy"
        )

    except Exception as e:
        result["error"] = str(e)
        result["summary"] = {"overall_health": "unknown", "error": str(e)}
        logger.warning(f"K8s status query failed: {e}")

    return result


def patch_kubernetes_deployment(
    deployment_name: str,
    namespace: str,
    patch: dict[str, Any],
) -> dict[str, Any]:
    """
    Apply a JSON patch to a Kubernetes deployment.

    Args:
        deployment_name: Name of the deployment to patch
        namespace: Kubernetes namespace
        patch: Dictionary with the patch to apply (strategic merge patch)

    Returns:
        Result dictionary with success status
    """
    result = {
        "deployment_name": deployment_name,
        "namespace": namespace,
        "patch_applied": patch,
        "success": False,
        "error": None,
        "timestamp": datetime.utcnow().isoformat(),
    }

    try:
        k8s = _get_k8s_client()
        apps_v1 = k8s.AppsV1Api()

        response = apps_v1.patch_namespaced_deployment(
            name=deployment_name,
            namespace=namespace,
            body=patch,
        )

        result["success"] = True
        result["new_replicas"] = response.spec.replicas
        logger.info(
            f"Patched deployment {deployment_name} in {namespace}: {patch}"
        )

    except Exception as e:
        result["error"] = str(e)
        logger.error(f"Failed to patch deployment {deployment_name}: {e}")

    return result


def trigger_rolling_restart(deployment_name: str, namespace: str) -> dict[str, Any]:
    """Trigger a rolling restart by patching the deployment annotation."""
    patch = {
        "spec": {
            "template": {
                "metadata": {
                    "annotations": {
                        "kubectl.kubernetes.io/restartedAt": datetime.utcnow().isoformat()
                    }
                }
            }
        }
    }
    return patch_kubernetes_deployment(deployment_name, namespace, patch)
