import re



GITHUB_URL = re.compile(r"(?<![\w.])(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+)")


def github_repos(text: str | None):
    """Every Github repo named in free text, as lowercase 'owner/name', no duplicates"""
    if not text:
        return []
    found = []
    for owner, name in GITHUB_URL.findall(text):
        name = name.removesuffix(".git").rstrip(".")
        if name:
            found.append(f"{owner}/{name}".lower())
            
    return list(dict.fromkeys(found))