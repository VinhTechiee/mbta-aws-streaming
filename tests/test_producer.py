import json, pathlib, sys, unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"producer"))
import handler
DOC = json.loads((ROOT/"sample_data/mbta_vehicles_response.synthetic.json").read_text())

class CollectorTests(unittest.TestCase):
    def test_join_and_null(self):
        r = list(handler.normalize(DOC,"now"))[0]
        self.assertEqual(r["payload"]["route_name"],"Red Line")
        self.assertIsNone(r["payload"]["stop_id"])
        self.assertIsNone(r["payload"]["speed"])
        self.assertEqual(r["source_updated_at"],DOC["data"][0]["attributes"]["updated_at"])
    def test_partial_retry_only_failed(self):
        c=Mock()
        c.put_records.side_effect=[{"Records":[{},{"ErrorCode":"ProvisionedThroughputExceededException"}]}, {"Records":[{}]}]
        r=list(handler.normalize(DOC,"now"))[0]
        self.assertEqual(handler.publish(c,"stream",[r,r],sleep=lambda _:None),2)
        self.assertEqual(len(c.put_records.call_args.kwargs["Records"]),1)
    def test_archive_before_publish(self):
        s,k=Mock(),Mock()
        order=[]
        s.put_object.side_effect=lambda **kw: order.append(("s3",kw["Body"]))
        k.put_records.side_effect=lambda **kw: (order.append(("kinesis",None)) or {"Records":[{}]})
        raw=json.dumps(DOC).encode()
        result=handler.collect(s,k,"bucket","stream","key","Red",fetcher=lambda *a:raw)
        self.assertEqual(order,[("s3",raw),("kinesis",None)])
        self.assertEqual(result["published"],1)
    def test_s3_failure_prevents_publish(self):
        s,k=Mock(),Mock()
        s.put_object.side_effect=RuntimeError("failed")
        with self.assertRaises(RuntimeError):
            handler.collect(s,k,"bucket","stream","key","Red",fetcher=lambda *a:json.dumps(DOC).encode())
        k.put_records.assert_not_called()
    def test_pagination_and_secret_strip(self):
        s,k=Mock(),Mock()
        k.put_records.return_value={"Records":[{}]}
        first={**DOC,"links":{"next":"/vehicles?page%5Boffset%5D=100&api_key=secret"}}
        f=Mock(side_effect=[json.dumps(first).encode(),json.dumps(DOC).encode()])
        result=handler.collect(s,k,"bucket","stream","key","Red",fetcher=f)
        self.assertEqual(result,{"pages":2,"published":2})
        self.assertNotIn("secret",f.call_args.args[0])
    def test_http_retry(self):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = b"{}"
        response.status = 200
        response.headers = {}
        with patch.object(handler.OPENER,"open",side_effect=[HTTPError("url",503,"unavailable",{},None), response]) as request, patch.object(handler.time,"sleep"):
            self.assertEqual(handler.fetch(handler.BASE+"/vehicles","secret"),b"{}")
            self.assertEqual(request.call_count,2)
    def test_wrong_host(self):
        with self.assertRaises(ValueError):
            handler.safe_url("https://example.org/vehicles")
    def test_missing_data(self):
        with self.assertRaises(ValueError):
            list(handler.normalize({},"now"))

if __name__=="__main__":
    unittest.main()
