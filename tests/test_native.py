import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cee.native import enroll_thread, receive_notification
from cee.registry import Registry
from cee.trust import enroll
from test_trust import SCOPE, credential


class NativeTests(unittest.TestCase):
    def test_scoped_native_delivery_and_opaque_runtime_ids(self):
        with TemporaryDirectory() as temporary:
            root=Path(temporary).resolve()
            state=Registry(root/"state")
            key=credential(root,"key",57)
            scope=SCOPE|{"package":"codex-runtime","skill":"lifecycle"}
            enroll(state,"observer","observer",scope,["controlled"],key)
            enroll_thread(state,"owned-stream","observer",scope,"thread-raw",key)
            message={"method":"turn/started","params":{"threadId":"thread-raw","turn":{
                "id":"turn-raw","status":"inProgress","items":["private"]}}}
            with self.assertRaises(ValueError):
                receive_notification(state,"owned-stream",message,key)
            self.assertEqual(receive_notification(state,"owned-stream",message,key,"controlled")["status"],"recorded")
            self.assertEqual(receive_notification(state,"owned-stream",message,key,"controlled")["status"],"duplicate")
            message["params"]["threadId"]="outside-thread"
            with self.assertRaises(ValueError):
                receive_notification(state,"owned-stream",message,key,"controlled")
            with state.connection() as db:
                serialized,basis=db.execute("SELECT payload,basis FROM evidence").fetchone()
            self.assertNotIn("raw",serialized)
            self.assertNotIn("private",serialized)
            payload=json.loads(serialized)
            self.assertEqual(basis,"controlled")
            self.assertEqual((payload["task_result"],payload["quality_acceptance"],payload["skill_usage"]),
                             ("unknown","unknown","unknown"))
