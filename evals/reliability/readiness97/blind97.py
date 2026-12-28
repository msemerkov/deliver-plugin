"""One private, in-memory offline grading round for the frozen #97 fixtures."""
from dataclasses import replace
import hashlib
import json
import re
import secrets

import score97
import verify97


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                     separators=(",", ":")).encode()).hexdigest()


def require(condition):
    if not condition:
        raise ValueError("invalid or stale blind grading evidence")


def answer(packet, labels):
    """Bind the answer to the packet actually presented to the assessor."""
    return dict(case=packet["case"], binding=digest(packet), labels=labels)


class Round:
    """Only packets and answers cross the simulated assessor boundary."""

    def __init__(self, candidates, claims, *, commitments=None):
        raw, gateway = verify97.block_evidence()
        verify97.verify_block(raw, gateway, verify97.load()[0])
        self._rows = score97.control_rows()
        self._cases = {}
        self._labels = {}
        self._phase = "defects"
        require(set(candidates) == set(claims) == set(score97.ORDER))
        for record in map(json.loads, raw.splitlines()):
            key = record["pair"], record["arm"]
            files = candidates[key]
            require(type(files) is dict and set(files) == set(record["files"]))
            for path, data in files.items():
                require(type(data) is bytes and hashlib.sha256(data).hexdigest() == record["files"][path])
            # Only synthetic claim labels, never arbitrary reviewer text or IDs.
            labels = claims[key]
            require(type(labels) is tuple and all(type(v) is str and re.fullmatch(r"C[1-9][0-9]*", v)
                                                  for v in labels))
            token = secrets.token_hex(16)
            require(token not in self._cases)
            product = next(v for k, v in files.items() if k.startswith("deliver_engine/"))
            receipt = None if commitments is None else commitments[key]
            self._cases[token] = (key, product.decode(), labels, digest([token, record, labels, receipt]))

    def _packet(self, token):
        _, code, claims, binding = self._cases[token]
        data = dict(case=token, phase=self._phase, code=code)
        if self._phase == "findings":
            data.update(defects=dict(self._labels[token]), claims=list(claims))
        data["binding"] = binding
        return data

    def packets(self):
        require(self._phase in ("defects", "findings"))
        # Random opaque handles determine order even when both snapshots coincide.
        return [self._packet(token) for token in sorted(self._cases)]

    def submit(self, answers):
        require(self._phase in ("defects", "findings"))
        require(type(answers) is list and len(answers) == len(self._cases))
        validated = {}
        for answer in answers:
            require(type(answer) is dict and set(answer) == {"case", "binding", "labels"})
            token, labels = answer["case"], answer["labels"]
            require(type(token) is str and token in self._cases and token not in validated)
            require(answer["binding"] == digest(self._packet(token)))
            if self._phase == "defects":
                require(type(labels) is dict)
                require(all(type(k) is str and re.fullmatch(r"D[1-9][0-9]*", k)
                            and v in ("BLOCKER", "MAJOR", "MINOR") for k, v in labels.items()))
                validated[token] = dict(labels)
            else:
                require(type(labels) is list and len(labels) == len(self._cases[token][2]))
                require(all(v is None or (type(v) is str and v in self._labels[token]) for v in labels))
                validated[token] = tuple(labels)
        if self._phase == "defects":
            self._labels = validated
            self._phase = "findings"
        else:
            self._matches = validated
            self._phase = "sealed"

    def reveal(self, times=None):
        require(self._phase == "sealed")
        graded = {}
        for token, (key, _, _, _) in self._cases.items():
            defects, matches = self._labels[token], self._matches[token]
            missed = set(defects).difference(matches)
            graded[key] = dict(defects=len(defects), missed=len(missed), findings=len(matches),
                               false_findings=matches.count(None),
                               missed_blockers=sum(defects[k] == "BLOCKER" for k in missed))
        rows = [replace(row, **graded[row.pair, row.arm]) for row in self._rows]
        if times is not None:
            rows = score97.with_times(rows, times)
        result = score97.summarize(rows, {})
        if times is not None:
            result["timing_source"] = "offline_gate_b"
        result["synthetic_grading"] = True
        self._phase = "closed"
        return result
