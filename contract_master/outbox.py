"""Ordered, single-flight updates. Ambiguous delivery never causes a blind resend."""
import json
import uuid
from .contracts import ContractError
from .store import Store


class BeforeSendError(ConnectionError):
    """Transport guarantees the remote write was never attempted."""


class RefusedBeforeWrite(ContractError):
    """The transport refused before any provider write; only a fresh lookup that finds nothing may reset it."""


def _is_refusal_receipt(saved):
    return (isinstance(saved, dict) and set(saved) == {"send_id", "error", "type"}
            and saved["type"] == "RefusedBeforeWrite" and isinstance(saved["error"], str)
            and isinstance(saved["send_id"], str) and bool(saved["send_id"]))


class SendNotAttempted(ContractError):
    """A trusted coordinator receipt; a current turn must authorize queue recovery."""

    def __init__(self, entry, reason):
        self.recovery = {key: entry[key] for key in ("key", "sequence", "send_id")}
        super().__init__("Outbox send was not attempted; preserve recovery receipt for a current turn: " + reason)


def error_receipt(exc):
    return json.dumps({"error": str(exc), "type": type(exc).__name__})


class Outbox:
    def __init__(self, store):
        self.store = store

    def flush_one(self, transport):
        # Commit 'sending' before network I/O so a crash cannot become a fresh send.
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM outbox WHERE status!='delivered' ORDER BY sequence LIMIT 1").fetchone()
            if not row:
                return "empty"
            entry = dict(row)
            if entry["status"] == "pending":
                entry["send_id"] = uuid.uuid4().hex
                db.execute("UPDATE outbox SET status='sending',receipt=? WHERE sequence=?",
                           (json.dumps({"send_id": entry["send_id"]}), entry["sequence"]))
        if entry["status"] != "pending":
            receipt = transport.lookup(entry)
            if receipt is None:
                try:
                    saved = json.loads(entry["receipt"])
                except (TypeError, ValueError):
                    saved = None
                if _is_refusal_receipt(saved):
                    absent = getattr(transport, "absent", None)
                    if callable(absent) and absent(entry):
                        entry["send_id"] = saved["send_id"]
                        raise SendNotAttempted(
                            entry, "refused before any write and a fresh read found no issue with its outbox key")
                return "uncertain"  # blocks later writes; preserve identity and operator recovery
        else:
            send_started = False
            try:
                # Serialize send authorization with turn takeover, after persisting 'sending'.
                with self.store.transaction() as db:
                    def authorize():
                        if self.store.authorize is not None:
                            try:
                                self.store.authorize(db)
                            except ContractError as rejected:
                                raise BeforeSendError("Turn lease lost before provider mutation") from rejected
                    send_started = True
                    receipt = transport.send(entry, authorize=authorize)
            except BeforeSendError as exc:
                try:
                    with self.store.transaction() as db:
                        db.execute("UPDATE outbox SET status='pending',receipt=? WHERE sequence=?",
                                   (error_receipt(exc), entry["sequence"]))
                except ContractError as rejected:
                    raise SendNotAttempted(entry, str(rejected)) from None
                return "offline"
            except Exception as exc:
                if not send_started:
                    raise SendNotAttempted(entry, str(exc)) from None
                if isinstance(exc, RefusedBeforeWrite):
                    refused = json.dumps({"send_id": entry["send_id"], "error": str(exc),
                                          "type": "RefusedBeforeWrite"})
                else:
                    refused = error_receipt(exc)
                try:
                    with self.store.transaction() as db:
                        db.execute("UPDATE outbox SET receipt=? WHERE sequence=? AND status!='delivered'",
                                   (refused, entry["sequence"]))
                except ContractError:
                    # Preserve provider writeId/nextSteps in the CLI error; the reservation stays uncertain.
                    raise exc from None
                return "uncertain"
        with self.store.transaction() as db:
            db.execute("UPDATE outbox SET status='delivered',receipt=? WHERE sequence=?",
                       (json.dumps(receipt), entry["sequence"]))
        return "delivered"

    def recover_not_sent(self, proof):
        """Use only a SendNotAttempted receipt from the trusted coordinator, never a timeout claim."""
        if (not isinstance(proof, dict) or set(proof) != {"key", "sequence", "send_id"}
                or type(proof["sequence"]) is not int
                or not all(isinstance(proof[key], str) and proof[key] for key in ("key", "send_id"))):
            raise ContractError("Invalid not-sent recovery receipt")
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM outbox WHERE sequence=? AND key=?",
                             (proof["sequence"], proof["key"])).fetchone()
            saved = json.loads(row["receipt"] or "null") if row else None
            recovered = {"not_sent": proof["send_id"]}
            if row and row["status"] == "pending" and saved == recovered:
                return "pending"
            not_sent = saved == {"send_id": proof["send_id"]}
            refused = _is_refusal_receipt(saved) and saved["send_id"] == proof["send_id"]
            if not row or row["status"] != "sending" or not (not_sent or refused):
                raise ContractError("Not-sent receipt does not match the current send; preserve readback recovery")
            db.execute("UPDATE outbox SET status='pending',receipt=? WHERE sequence=?",
                       (json.dumps(recovered), proof["sequence"]))
        return "pending"

    def flush_all(self, transport):
        delivered = 0
        while True:
            outcome = self.flush_one(transport)
            if outcome != "delivered":
                return {"delivered": delivered, "status": outcome}
            delivered += 1

    def enqueue(self, key, issue, payload):
        with self.store.transaction() as db:
            Store.enqueue(db, key, issue, payload)
