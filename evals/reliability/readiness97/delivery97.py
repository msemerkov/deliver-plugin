"""Offline publication recovery for pilot 97. No GitHub writer or operator decision."""
from contextlib import contextmanager
import fcntl
import json
import os
import secrets

import batch97
import repository97
import staging97


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


@contextmanager
def exclusive(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",",":")).encode()


class Attempt:
    def __init__(self, candidate, forge):
        self.candidate = candidate
        self.forge = forge
        self.branch = f"pilot97/{candidate.binding.pair}-light"
        self.head = candidate.pin.head
        self.directory = candidate.journal
        self.prefix = candidate.binding.pair + "-fixture-"
        self.identity = dict(branch=self.branch, head=self.head, base=repository97.BASE,
                             binding=candidate.pin.digest, scope="local-rehearsal")

    def read(self, name):
        return batch97.read(self.directory, self.prefix + name)

    def save(self, name, value):
        staging97.install(self.directory, self.prefix + name, encode(value))

    def observe(self):
        state = self.forge.observe(self.branch)
        require(state["base"] == repository97.BASE, "base changed")
        require(state["head"] in (None,self.head), "branch moved")
        requests = state["requests"]
        require(type(requests) is list and len(requests) <= 1, "ambiguous request list")
        return state["head"], requests

    def intent(self, marker):
        expected = dict(self.identity, marker=marker)
        require(self.read("push") == encode(expected), "push intent changed")
        return expected

    def confirm(self, marker):
        intent = self.intent(marker)
        require(self.read("draft") == encode(intent), "draft intent changed")
        head, requests = self.observe()
        require(head == self.head and len(requests) == 1, "missing draft or branch")
        pr = requests[0]
        require(type(pr["number"]) is int and pr["number"] > 0 and pr["draft"] is True
                and pr["branch"] == self.branch and pr["base"] == "main"
                and pr["head"] == self.head and pr["marker"] == marker
                and pr["state"] == "open", "draft identity mismatch")
        return dict(intent,number=pr["number"])

    def run(self, checkpoint):
        prior = self.read("push")
        draft, result = self.read("draft"), self.read("result")
        head, requests = self.observe()
        if prior is None:
            require(head is None and not requests and draft is None and result is None,
                    "pre-existing branch, request or journal")
            marker = secrets.token_hex(16)
            self.save("push",dict(self.identity,marker=marker))
            checkpoint("push_intent")
            self.intent(marker)
            require(self.observe() == (None,[]), "destination changed before push")
            self.candidate.check()
            self.forge.push(self.candidate.root,self.branch,self.head)
            checkpoint("pushed")
        else:
            marker = json.loads(prior)["marker"]
            require(isinstance(marker,str) and len(marker)==32,"missing marker")
        intent = self.intent(marker)
        head, requests = self.observe()
        require(head == self.head,"unknown push outcome, reconcile before continuing")
        if draft is None:
            require(not requests and result is None, "draft without local intent")
            self.save("draft",intent)
            checkpoint("draft_intent")
            require(self.read("draft") == encode(self.intent(marker)), "draft intent changed")
            require(self.observe() == (self.head,[]), "destination changed before draft")
            self.candidate.check()
            self.forge.draft(self.branch,self.head,marker)
            checkpoint("opened")
        receipt = self.confirm(marker)
        self.candidate.check()
        if result is None:
            self.save("result",receipt)
            checkpoint("recorded")
        require(self.read("result") == encode(receipt) and self.confirm(marker) == receipt,
                "changed publication receipt")
        self.candidate.check()
        return receipt


def rehearse(candidate, forge, checkpoint=lambda point:None):
    """Run only with the disposable fixture, never as an authorization to publish."""
    require(candidate.journal is not None, "independent controller journal required")
    with exclusive(candidate.journal):
        candidate.check()
        return Attempt(candidate,forge).run(checkpoint)
