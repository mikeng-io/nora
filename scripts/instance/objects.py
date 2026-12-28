"""An agent's part of the shared object store: one bucket and one user that opens it alone.

It is asked from inside its own container, whose environment has the credentials of its root."""

from __future__ import annotations

import json
import re

from .docker import StepError, docker, server
from .record import Agent, Installation, RefusedError

_ADMIN = "/rustfs/admin/v3"
_WITHIN = 90.0  #: Longer than curl's own limit, so that only a Docker that hangs meets it.
_ANSWER = "/tmp/.asked"  # noqa: S108 -- in the server's own container
#: What is sent comes by the environment, never by the input: curl reads that to its end before its
#: own time limit starts, so it would wait for ever where Docker doesn't tell it the end.
_ASK = """\
exec curl -sS -m 60 -o "$3" -w '%{http_code}' --aws-sigv4 aws:amz:us-east-1:s3 -K /dev/fd/3 \\
  -X "$1" -H "x-minio-force-delete: $4" --data-binary "${ASKED_WITH:+@/dev/fd/4}" \\
  "http://127.0.0.1:9000$2" 3<<END 4<<BODY
user = "${ASKED_AS:-$RUSTFS_ROOT_USER:$RUSTFS_ROOT_PASSWORD}"
END
$ASKED_WITH
BODY
"""


class Objects:
    def __init__(self, home: Installation) -> None:
        found = server(home.project, "rustfs")
        if found is None:
            raise RefusedError("the object store of this installation does not run")
        self.container = found

    def _ask(self, method: str, path: str, body: str = "", *, user: tuple[str, str] | None = None,
             delete_all: bool = False, answer: str = "/dev/null") -> str:
        env = {"ASKED_WITH": body} | ({} if user is None else {"ASKED_AS": ":".join(user)})
        flags = [word for name in env for word in ("-e", name)]
        return docker("exec", *flags, self.container, "sh", "-c", _ASK, "sh", method, path,
                      answer, "true" if delete_all else "false", env=env,
                      step="ask the object store", within=_WITHIN)

    def _done(self, code: str, *also: str) -> None:
        if code not in ("200", "204", *also):
            raise StepError(f"the object store answered {code}")

    def there(self, bucket: str) -> bool:
        code = self._ask("GET", f"/{bucket}?list-type=2&max-keys=1")
        self._done(code, "404")
        return code != "404"

    def make(self, bucket: str, user: str, password: str) -> None:
        """Make the bucket where it is not there, and a user with every right on it and no other."""
        if not self.there(bucket):
            self._done(self._ask("PUT", f"/{bucket}"))
        policy = json.dumps({"Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Action": ["s3:*"],
            "Resource": [f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/*"]}]})
        self._done(self._ask("PUT", f"{_ADMIN}/add-canned-policy?name={user}", policy))
        self._done(self._ask("PUT", f"{_ADMIN}/add-user?accessKey={user}",
                             json.dumps({"secretKey": password, "status": "enabled"})))
        self._done(self._ask("PUT", f"{_ADMIN}/set-user-or-group-policy?policyName={user}"
                             f"&userOrGroup={user}&isGroup=false"))

    def make_for(self, agent: Agent, password: str) -> None:
        if f"bucket {agent.bucket}" not in agent.made and self.there(agent.bucket):
            raise RefusedError(f"the object store has a bucket {agent.bucket} already")
        agent.will_make(f"bucket {agent.bucket}")
        self.make(agent.bucket, agent.bucket, password)

    def opens(self, user: str, password: str, bucket: str) -> bool:
        code = self._ask("GET", f"/{bucket}?list-type=2&max-keys=1", user=(user, password))
        self._done(code, "403")
        return code != "403"

    def count(self, bucket: str) -> str:
        """How many objects a bucket holds, told as «1000 or more» past what one answer has."""
        listed = self._read(f"/{bucket}?list-type=2")
        found = re.search(r"<KeyCount>(\d+)</KeyCount><IsTruncated>(\w+)", listed)
        if found is None:
            return "0"
        return found[1] + (" or more" if found[2] == "true" else "")

    def _read(self, path: str) -> str:
        self._done(self._ask("GET", path, answer=_ANSWER), "404")
        return docker("exec", self.container, "sh", "-c", f"cat {_ANSWER}; rm {_ANSWER}",
                      step="read the object store's answer")

    def remove_user(self, user: str) -> None:
        if user in json.loads(self._read(f"{_ADMIN}/list-users")):
            self._done(self._ask("DELETE", f"{_ADMIN}/remove-user?accessKey={user}"))
        if user in json.loads(self._read(f"{_ADMIN}/list-canned-policies")):
            self._done(self._ask("DELETE", f"{_ADMIN}/remove-canned-policy?name={user}"))

    def forget(self, agent: Agent) -> None:
        if f"bucket {agent.bucket}" not in agent.made:
            return
        self.remove_user(agent.bucket)
        self._done(self._ask("DELETE", f"/{agent.bucket}", delete_all=True), "404")
