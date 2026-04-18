"""
GitHub PR creation tool for the self-healing agent.
Used for configuration fixes that require human review.
"""
import logging
import os
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPO = os.getenv("GITHUB_REPO", "")


def open_github_pr(
    title: str,
    description: str,
    file_changes: list[dict[str, str]],
    base_branch: str = "main",
) -> dict[str, Any]:
    """
    Create a GitHub PR with proposed configuration fixes.

    Args:
        title: PR title (keep under 70 chars)
        description: Detailed PR description in Markdown
        file_changes: List of dicts with 'path' and 'content' keys
        base_branch: Base branch to merge into (default: main)

    Returns:
        Dictionary with PR URL and details
    """
    result = {
        "success": False,
        "pr_url": None,
        "pr_number": None,
        "branch_name": None,
        "error": None,
        "timestamp": datetime.utcnow().isoformat(),
    }

    if not GITHUB_TOKEN or not GITHUB_REPO:
        result["error"] = "GITHUB_TOKEN or GITHUB_REPO not configured"
        logger.warning("GitHub PR creation skipped: missing credentials")
        return result

    try:
        from github import Github, GithubException

        g = Github(GITHUB_TOKEN)
        repo = g.get_repo(GITHUB_REPO)

        # Create a new branch
        branch_name = f"agent/fix-{datetime.utcnow().strftime('%Y%m%d-%H%M%S')}"
        result["branch_name"] = branch_name

        # Get base branch SHA
        base_ref = repo.get_branch(base_branch)
        base_sha = base_ref.commit.sha

        # Create new branch
        repo.create_git_ref(ref=f"refs/heads/{branch_name}", sha=base_sha)
        logger.info(f"Created branch {branch_name}")

        # Commit file changes
        for change in file_changes:
            file_path = change["path"]
            new_content = change["content"]
            commit_message = change.get("message", f"agent: update {file_path}")

            try:
                # Try to get existing file
                existing = repo.get_contents(file_path, ref=branch_name)
                repo.update_file(
                    path=file_path,
                    message=commit_message,
                    content=new_content,
                    sha=existing.sha,
                    branch=branch_name,
                )
            except GithubException:
                # File doesn't exist, create it
                repo.create_file(
                    path=file_path,
                    message=commit_message,
                    content=new_content,
                    branch=branch_name,
                )

            logger.info(f"Committed {file_path} to {branch_name}")

        # Create PR
        pr_body = f"""## 🤖 Self-Healing Agent Proposed Fix

{description}

---
*This PR was automatically created by the Self-Healing AI Infrastructure Brain.*
*Triggered at: {datetime.utcnow().isoformat()}*
*Review carefully before merging.*
"""

        pr = repo.create_pull(
            title=title,
            body=pr_body,
            head=branch_name,
            base=base_branch,
        )

        result["success"] = True
        result["pr_url"] = pr.html_url
        result["pr_number"] = pr.number

        logger.info(f"Created PR #{pr.number}: {pr.html_url}")

    except ImportError:
        result["error"] = "PyGithub not installed"
        logger.error("PyGithub not available")
    except Exception as e:
        result["error"] = str(e)
        logger.error(f"GitHub PR creation failed: {e}")

    return result
