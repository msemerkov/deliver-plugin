"""One separate, fixture-only decision for a local bare Git and simulated draft."""
import json
import secrets

import gate97
import pair97
import prepare97
import repository97
import staging97


def context(book, pair, repo):
    light = pair97.verify(book,pair)
    source = pair97.checkout(book,pair,"light")
    root = source.parent
    if repo != root/"remote.git" or repo.resolve(strict=True) != repo or not repo.is_dir():
        raise ValueError("unexpected local destination")
    def git(*args):
        return prepare97.git(repo,"--no-replace-objects",*args).strip()
    if (git("rev-parse","--is-bare-repository") != b"true" or git("remote")
            or git("rev-parse","refs/heads/main") != repository97.BASE.encode()):
        raise ValueError("wrong destination base")
    info = repo.stat()
    pin = staging97.lookup(source,root/"private",root/"journal",pair,light["flow"],light["revision"])
    binding = staging97.load(source,root/"private",pin)
    if binding.state_hash != light["state"]:
        raise ValueError("changed publication binding")
    return dict(scope="offline-only", pair=pair, destination=str(repo), device=info.st_dev,
                inode=info.st_ino, base=repository97.BASE, target="main",
                branch=f"pilot97/{pair}-light", head=pin.head, pin=pin.digest,
                records=[dict(row) for row in pair97.records(book,pair)],
                actions=["push","draft"])


def decide(book, pair, repo, candidate, ask):
    with book.mutex:
        candidate.check()
        before = context(book,pair,repo)
        if (candidate.binding.pair != pair or candidate.pin.head != before["head"]
                or candidate.pin.digest != before["pin"]):
            raise ValueError("wrong publication candidate")
        if pair in book.data.get("local_publications",{}):
            raise ValueError("already decided")
        challenge = gate97.digest([before,secrets.token_hex(16)])[:24]
        prompt = ("OFFLINE REHEARSAL ONLY. One local push and one simulated draft.\n"
                  + json.dumps(before,sort_keys=True,indent=2)
                  + "\nType reject or the following line to proceed.\npublish-local "+challenge+"\n")
        response = ask(prompt)
        if response not in ("reject\n","publish-local "+challenge+"\n"):
            raise ValueError("invalid publication response")
        candidate.check()
        if (context(book,pair,repo) != before or pair in book.data.get("local_publications",{})):
            raise ValueError("stale publication decision")
        approved = response != "reject\n"
        book.data.setdefault("local_publications",{})[pair] = dict(
            context=before,approved=approved,claimed=[])
        book.save()
        return approved


def verify(book, pair, repo):
    with book.mutex:
        current = context(book,pair,repo)
        row = book.data.get("local_publications",{}).get(pair)
        if (not row or row.get("approved") is not True or row.get("context") != current
                or row.get("claimed") not in ([],["push"],["push","draft"])):
            raise ValueError("missing, rejected or stale publication decision")
        return current


def claim(book, pair, repo, action, branch, head):
    """Persist before the side effect. An interrupted attempt needs reconciliation."""
    with book.mutex:
        current = verify(book,pair,repo)
        claimed = book.data["local_publications"][pair]["claimed"]
        if (current["actions"][len(claimed):len(claimed)+1] != [action]
                or branch != current["branch"] or head != current["head"]):
            raise ValueError("wrong or duplicate publication action")
        refs = prepare97.git(repo,"for-each-ref","--format=%(objectname)","refs/heads/"+branch)
        if refs != (b"" if action=="push" else (head+"\n").encode()):
            raise ValueError("wrong destination branch")
        claimed.append(action)
        book.save()
