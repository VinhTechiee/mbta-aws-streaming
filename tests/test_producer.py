import base64
import io
import json
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import UTC, datetime
from email.message import Message
from email.utils import format_datetime
from http.client import HTTPResponse
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request

from producer import handler

FIXTURES = Path(__file__).resolve().parents[1] / "sample_data"
RAW = (FIXTURES / "mbta_vehicles_response.synthetic.json").read_bytes()
DOC = json.loads(RAW)
RECORD = json.loads((FIXTURES / "vehicle_record.synthetic.json").read_bytes())
STAMP = RECORD["collected_at"]
SECRET = "synthetic-test-credential-123456"
VEHICLES_URL = handler.BASE + "/vehicles"
AWS_ADMISSION_MS = handler.AWS_CALL_MS + handler.DEADLINE_MARGIN_MS
FETCH_ADMISSION_MS = handler.HTTP_ATTEMPT_MS + AWS_ADMISSION_MS
ACK = {"ShardId": "shardId-000000000000", "SequenceNumber": "123"}
THROTTLED = {
    "ErrorCode": "ProvisionedThroughputExceededException",
    "ErrorMessage": SECRET,
}
INTERNAL_FAILURE = {"ErrorCode": "InternalFailure"}


def kinesis_result(*outcomes):
    return {
        "FailedRecordCount": sum("ErrorCode" in item for item in outcomes),
        "Records": list(outcomes),
    }


def http_response(body, headers=b"", declared_length=None):
    size = len(body) if declared_length is None else declared_length
    wire = (
        b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n" % size + headers + b"\r\n" + body
    )
    response = HTTPResponse(Mock(makefile=Mock(return_value=io.BytesIO(wire))))
    response.begin()
    return response


def http_error(code, headers=None):
    return HTTPError(
        VEHICLES_URL + "?api_key=" + SECRET,
        code,
        SECRET,
        headers or {},
        io.BytesIO(SECRET.encode()),
    )


class HttpTests(unittest.TestCase):
    def test_sends_key_in_header_and_filters_log_fields(self):
        response = http_response(RAW, f"x-ratelimit-remaining: {SECRET}\r\n".encode())
        url = VEHICLES_URL + "?API_KEY=" + SECRET + "#fragment"
        with patch.object(
            handler.OPENER, "open", return_value=response
        ) as open_request:
            with self.assertLogs(handler.log, level="INFO") as logs:
                self.assertEqual(handler.fetch(url, SECRET), RAW)
        request = open_request.call_args.args[0]
        self.assertEqual(request.full_url, VEHICLES_URL)
        self.assertEqual(request.get_header("X-api-key"), SECRET)
        self.assertEqual(request.get_header("Accept"), "application/vnd.api+json")
        self.assertEqual(
            open_request.call_args.kwargs["timeout"], handler.HTTP_TIMEOUT_SECONDS
        )
        self.assertIn('"rate_remaining": null', logs.output[0])
        self.assertNotIn(SECRET, logs.output[0])

    def test_transient_http_and_network_errors_retry_within_cap(self):
        unavailable = http_error(503)
        with (
            patch.object(
                handler.OPENER,
                "open",
                side_effect=[unavailable, URLError(SECRET), http_response(RAW)],
            ) as send,
            patch.object(handler.time, "sleep") as sleep,
            patch.object(handler.random, "random", return_value=0),
        ):
            self.assertEqual(handler.fetch(VEHICLES_URL, SECRET), RAW)
        self.assertEqual(send.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
        self.assertTrue(unavailable.fp.closed)

    def test_permanent_http_errors_stop_without_logging_details(self):
        for status in (301, 401, 403, 404):
            with self.subTest(status=status):
                error = http_error(status)
                with patch.object(handler.OPENER, "open", side_effect=error) as send:
                    with self.assertRaisesRegex(
                        handler.CollectionError, f"MBTA HTTP {status}"
                    ) as result:
                        handler.fetch(VEHICLES_URL, SECRET)
                send.assert_called_once()
                self.assertTrue(error.fp.closed)
                self.assertNotIn(SECRET, str(result.exception))
                self.assertTrue(result.exception.__suppress_context__)

    def test_redirect_handler_declines_https_redirect(self):
        request = Request(VEHICLES_URL, headers={"x-api-key": SECRET})
        headers = Message()
        headers["Location"] = "https://other.invalid/vehicles"
        redirect = next(
            item
            for item in handler.OPENER.handlers
            if isinstance(item, handler.NoRedirect)
        )
        self.assertIsNone(
            redirect.http_error_302(request, io.BytesIO(), 302, "Found", headers)
        )

    def test_rate_limit_uses_later_reset_and_retry_after(self):
        error = http_error(429, {"Retry-After": "3", "x-ratelimit-reset": "1004"})
        with (
            patch.object(
                handler.OPENER, "open", side_effect=[error, http_response(RAW)]
            ),
            patch.object(handler.time, "time", return_value=1000),
            patch.object(handler.time, "sleep") as sleep,
        ):
            self.assertEqual(handler.fetch(VEHICLES_URL, SECRET), RAW)
        sleep.assert_called_once_with(4)

    def test_long_retry_after_date_and_rate_reset_defer_poll(self):
        date = format_datetime(datetime.fromtimestamp(1010, UTC), usegmt=True)
        for status, headers in (
            (503, {"Retry-After": date}),
            (429, {"x-ratelimit-reset": "1060"}),
        ):
            with self.subTest(status=status):
                with (
                    patch.object(
                        handler.OPENER, "open", side_effect=http_error(status, headers)
                    ) as send,
                    patch.object(handler.time, "time", return_value=1000),
                    patch.object(handler.time, "sleep") as sleep,
                    self.assertRaisesRegex(handler.CollectionError, "retry deferred"),
                ):
                    handler.fetch(VEHICLES_URL, SECRET)
                send.assert_called_once()
                sleep.assert_not_called()

    def test_invalid_rate_headers_and_exhaustion(self):
        with (
            patch.object(
                handler.OPENER,
                "open",
                side_effect=[
                    http_error(
                        429, {"Retry-After": "invalid", "x-ratelimit-reset": "NaN"}
                    )
                    for _ in range(3)
                ],
            ) as send,
            patch.object(handler.time, "sleep") as sleep,
            self.assertRaisesRegex(handler.CollectionError, "exhausted retries"),
        ):
            handler.fetch(VEHICLES_URL, SECRET)
        self.assertEqual(send.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_no_http_request_when_archive_time_cannot_be_reserved(self):
        context = Mock(
            get_remaining_time_in_millis=Mock(return_value=FETCH_ADMISSION_MS - 1)
        )
        with patch.object(handler.OPENER, "open") as send:
            with self.assertRaisesRegex(
                handler.CollectionError, "Insufficient Lambda time"
            ):
                handler.fetch(VEHICLES_URL, SECRET, context)
        send.assert_not_called()

    def test_no_http_backoff_when_next_attempt_does_not_fit(self):
        context = Mock(
            get_remaining_time_in_millis=Mock(side_effect=[55_000, FETCH_ADMISSION_MS])
        )
        with (
            patch.object(handler.OPENER, "open", side_effect=http_error(429)) as send,
            patch.object(handler.time, "sleep") as sleep,
            self.assertRaisesRegex(handler.CollectionError, "Insufficient Lambda time"),
        ):
            handler.fetch(VEHICLES_URL, SECRET, context)
        send.assert_called_once()
        sleep.assert_not_called()

    def test_short_read_retries_the_entire_page(self):
        truncated = http_response(RAW, declared_length=len(RAW) + 17)
        with (
            patch.object(
                handler.OPENER, "open", side_effect=[truncated, http_response(RAW)]
            ) as send,
            patch.object(handler.time, "sleep"),
        ):
            self.assertEqual(handler.fetch(VEHICLES_URL, SECRET), RAW)
        self.assertEqual(send.call_count, 2)

    def test_streaming_body_deadline_includes_open(self):
        with (
            patch.object(
                handler.OPENER,
                "open",
                side_effect=[http_response(RAW), http_response(RAW)],
            ) as send,
            patch.object(handler.time, "monotonic", side_effect=[0] + [9] * 6),
            patch.object(handler.time, "sleep"),
        ):
            self.assertEqual(handler.fetch(VEHICLES_URL, SECRET), RAW)
        self.assertEqual(send.call_count, 2)

    def test_excessively_large_response_is_rejected_without_retry(self):
        for declared_length in (None, handler.MAX_RESPONSE_BYTES + 1):
            with self.subTest(declared_length=declared_length):
                response = http_response(RAW, declared_length=declared_length)
                if declared_length is None:
                    response.length = None
                with (
                    patch.object(handler, "MAX_RESPONSE_BYTES", len(RAW) - 1),
                    patch.object(handler.OPENER, "open", return_value=response) as send,
                    self.assertRaisesRegex(handler.CollectionError, "size limit"),
                ):
                    handler.fetch(VEHICLES_URL, SECRET)
                send.assert_called_once()

    def test_echoed_credential_is_never_archived_or_logged(self):
        key = SECRET + "+"
        body = json.dumps(
            {"data": [], "links": {"next": "?api_key=" + quote(key, safe="")}}
        ).encode()
        s3, kinesis = Mock(), Mock()
        with patch.object(handler.OPENER, "open", return_value=http_response(body)):
            with self.assertLogs(handler.log, level="INFO") as logs:
                with self.assertRaisesRegex(
                    handler.CollectionError, "contains the request credential"
                ):
                    handler.collect(s3, kinesis, "bucket", "stream", key, "Red")
        s3.put_object.assert_not_called()
        kinesis.put_records.assert_not_called()
        self.assertNotIn(SECRET, "\n".join(logs.output))

    def test_rejects_invalid_key_before_request(self):
        with patch.object(handler.OPENER, "open") as send:
            with self.assertRaisesRegex(handler.CollectionError, "API key format"):
                handler.fetch(VEHICLES_URL, SECRET + "\r\nX-Injected: go")
        send.assert_not_called()


class ContractTests(unittest.TestCase):
    def test_producer_matches_both_consumer_fixtures(self):
        capture = json.loads((FIXTURES / "kinesis_event.synthetic.json").read_bytes())
        example = capture["Records"][0]["kinesis"]
        records = list(handler.normalize(DOC, STAMP))
        self.assertEqual(records, [RECORD])
        client = Mock()
        client.put_records.return_value = kinesis_result(ACK)
        handler.publish(client, "stream", records)
        entry = client.put_records.call_args.kwargs["Records"][0]
        self.assertEqual(
            json.loads(entry["Data"]), json.loads(base64.b64decode(example["data"]))
        )
        self.assertEqual(entry["PartitionKey"], example["partitionKey"])

    def test_relationships_join_by_type_and_id_and_allow_missing_included(self):
        doc = deepcopy(DOC)
        relationships = doc["data"][0]["relationships"]
        relationships["route"]["data"]["id"] = "shared"
        relationships["stop"]["data"] = {"type": "stop", "id": "shared"}
        doc["included"] = [
            {"type": "stop", "id": "shared", "attributes": {"name": "Synthetic stop"}},
            {
                "type": "route",
                "id": "shared",
                "attributes": {"long_name": "Synthetic route"},
            },
        ]
        payload = next(handler.normalize(doc, STAMP))["payload"]
        self.assertEqual(payload["route_name"], "Synthetic route")
        self.assertEqual(payload["stop_name"], "Synthetic stop")
        self.assertEqual(payload["trip_id"], "demo-trip")
        self.assertIsNone(payload["trip_headsign"])

    def test_missing_attributes_and_linkage_are_nullable(self):
        doc = {
            "data": [
                {
                    "type": "vehicle",
                    "id": "demo",
                    "relationships": {"stop": {"links": {}}},
                }
            ]
        }
        record = next(handler.normalize(doc, STAMP))
        self.assertIsNone(record["source_updated_at"])
        self.assertTrue(
            all(
                value is None for key, value in record["payload"].items() if key != "id"
            )
        )
        self.assertEqual(list(handler.normalize({"data": []}, STAMP)), [])

    def test_malformed_document_or_vehicle_rejects_page(self):
        for doc in (
            [],
            {},
            {"data": None},
            {"data": [], "errors": []},
            {"data": [], "included": None},
            {"data": [None]},
            {"data": [{"type": "trip", "id": "demo"}]},
            {"data": [{"type": "vehicle", "id": 1}]},
        ):
            with self.subTest(doc=doc), self.assertRaises(handler.CollectionError):
                list(handler.normalize(doc, STAMP))

    def test_malformed_or_wrong_type_to_one_linkage_is_rejected(self):
        for linkage in ([], {"type": "trip", "id": "Red"}, {"type": "route", "id": ""}):
            with self.subTest(linkage=linkage):
                doc = deepcopy(DOC)
                doc["data"][0]["relationships"]["route"]["data"] = linkage
                with self.assertRaises(handler.CollectionError):
                    list(handler.normalize(doc, STAMP))

    def test_duplicate_included_identity_rejects_ambiguous_join(self):
        doc = deepcopy(DOC)
        doc["included"].append(doc["included"][0])
        with self.assertRaisesRegex(handler.CollectionError, "Duplicate"):
            list(handler.normalize(doc, STAMP))


class KinesisTests(unittest.TestCase):
    def test_partial_retry_only_failed_entries_keeps_bytes_and_key(self):
        records = [deepcopy(RECORD) for _ in range(3)]
        for index, record in enumerate(records):
            record["payload"]["id"] = str(index)
        client, sleep = Mock(), Mock()
        client.put_records.side_effect = [
            kinesis_result(ACK, THROTTLED, INTERNAL_FAILURE),
            kinesis_result(INTERNAL_FAILURE, ACK),
            kinesis_result(ACK),
        ]
        with self.assertLogs(handler.log, level="INFO") as logs:
            self.assertEqual(handler.publish(client, "stream", records, sleep=sleep), 3)
        first, second, third = [
            call.kwargs["Records"] for call in client.put_records.call_args_list
        ]
        self.assertEqual(second, first[1:])
        self.assertEqual(third, first[1:2])
        self.assertEqual(sleep.call_count, 2)
        self.assertNotIn(SECRET, "\n".join(logs.output))

    def test_batch_cap_and_id_fallback(self):
        record = deepcopy(RECORD)
        record["payload"]["route_id"] = None
        record["payload"]["id"] = "démo"
        client = Mock()
        client.put_records.side_effect = [
            kinesis_result(*([ACK] * 40)),
            kinesis_result(ACK),
        ]
        self.assertEqual(handler.publish(client, "stream", [record] * 41), 41)
        batches = [call.kwargs["Records"] for call in client.put_records.call_args_list]
        self.assertEqual([len(batch) for batch in batches], [40, 1])
        self.assertEqual(batches[0][0]["PartitionKey"], "démo")
        self.assertIn("démo".encode(), batches[0][0]["Data"])

    def test_invalid_record_in_later_batch_prevents_all_writes(self):
        for field, value in (
            ("route_id", "é" * 129),
            ("label", "x" * 100_001),
            ("latitude", float("nan")),
            ("label", "\ud800"),
        ):
            with self.subTest(field=field):
                record = deepcopy(RECORD)
                record["payload"][field] = value
                client = Mock()
                with self.assertRaises(handler.CollectionError):
                    handler.publish(client, "stream", [RECORD] * 40 + [record])
                client.put_records.assert_not_called()

    def test_unknown_or_malformed_outcomes_fail_without_retry(self):
        for result in (
            None,
            {},
            kinesis_result(),
            kinesis_result({}),
            kinesis_result({"ErrorCode": SECRET}),
            {"Records": [THROTTLED], "FailedRecordCount": 0},
        ):
            client = Mock()
            client.put_records.return_value = result
            with (
                self.subTest(result=result),
                self.assertRaises(handler.CollectionError) as caught,
            ):
                handler.publish(client, "stream", [RECORD])
            self.assertNotIn(SECRET, str(caught.exception))
            client.put_records.assert_called_once()

    def test_retry_exhaustion_stops_later_batches(self):
        client, sleep = Mock(), Mock()
        client.put_records.side_effect = [kinesis_result(*([ACK] * 39), THROTTLED)] + [
            kinesis_result(THROTTLED)
        ] * 3
        with self.assertRaisesRegex(
            handler.CollectionError, "rejected 1 records after retries"
        ):
            handler.publish(client, "stream", [RECORD] * 41, sleep=sleep)
        self.assertEqual(client.put_records.call_count, 4)
        self.assertEqual(sleep.call_count, 3)

    def test_budget_checked_before_write_and_before_backoff(self):
        for times, calls in (([6_999], 0), ([10_000, 7_000], 1)):
            with self.subTest(times=times):
                client, sleep = Mock(), Mock()
                client.put_records.return_value = kinesis_result(THROTTLED)
                context = Mock(get_remaining_time_in_millis=Mock(side_effect=times))
                with self.assertRaisesRegex(
                    handler.CollectionError, "Insufficient Lambda time"
                ):
                    handler.publish(client, "stream", [RECORD], context, sleep=sleep)
                self.assertEqual(client.put_records.call_count, calls)
                sleep.assert_not_called()

    def test_budget_checked_between_batches(self):
        context = Mock(get_remaining_time_in_millis=Mock(side_effect=[10_000, 6_999]))
        client = Mock()
        client.put_records.return_value = kinesis_result(*([ACK] * 40))
        with self.assertRaisesRegex(
            handler.CollectionError, "Insufficient Lambda time"
        ):
            handler.publish(client, "stream", [RECORD] * 41, context)
        client.put_records.assert_called_once()


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.s3, self.kinesis = Mock(), Mock()
        self.kinesis.put_records.return_value = kinesis_result(ACK)

    def collect(self, fetcher=None, context=None):
        if fetcher is None:
            fetcher = Mock(return_value=RAW)
        return handler.collect(
            self.s3, self.kinesis, "bucket", "stream", SECRET, "Red", context, fetcher
        )

    def test_archive_byte_for_byte_before_publish_with_replay_timestamp(self):
        calls = Mock()
        calls.attach_mock(self.s3, "s3")
        calls.attach_mock(self.kinesis, "kinesis")
        context = Mock(
            aws_request_id="request-id",
            get_remaining_time_in_millis=Mock(return_value=55_000),
        )
        with patch.object(handler, "utc", return_value=STAMP):
            self.assertEqual(
                self.collect(context=context), {"published": 1, "pages": 1}
            )
        self.assertEqual(
            [item[0] for item in calls.mock_calls],
            ["s3.put_object", "kinesis.put_records"],
        )
        archive = self.s3.put_object.call_args.kwargs
        self.assertEqual(archive["Body"], RAW)
        self.assertEqual(
            archive["Key"],
            "raw/vehicle/2026/11/29/14/vehicle_140005_request-id_000.json",
        )
        self.assertEqual(archive["Metadata"], {"collected-at": STAMP})
        self.assertEqual(
            list(
                handler.normalize(
                    json.loads(archive["Body"]), archive["Metadata"]["collected-at"]
                )
            ),
            [RECORD],
        )

    def test_archive_failure_or_low_time_prevents_publish(self):
        context = Mock(
            aws_request_id="request-id",
            get_remaining_time_in_millis=Mock(return_value=AWS_ADMISSION_MS - 1),
        )
        with self.assertRaisesRegex(
            handler.CollectionError, "Insufficient Lambda time for S3"
        ):
            self.collect(context=context)
        self.s3.put_object.assert_not_called()
        self.s3.put_object.side_effect = RuntimeError(SECRET)
        with self.assertLogs(handler.log, level="INFO") as logs:
            with self.assertRaisesRegex(
                handler.CollectionError, "Collector archive"
            ) as caught:
                self.collect()
        self.assertNotIn(SECRET, "\n".join(logs.output) + str(caught.exception))
        self.kinesis.put_records.assert_not_called()

    def test_malformed_page_is_archived_but_never_partially_published(self):
        invalid_vehicle = {
            **DOC,
            "data": [DOC["data"][0], {"type": "trip", "id": "invalid"}],
        }
        for body in (b"invalid JSON", json.dumps(invalid_vehicle).encode()):
            with (
                self.subTest(body=body),
                self.assertRaisesRegex(handler.CollectionError, "Collector normalize"),
            ):
                self.collect(Mock(return_value=body))
            self.assertEqual(self.s3.put_object.call_args.kwargs["Body"], body)
            self.kinesis.put_records.assert_not_called()

    def metric_lines(self, run):
        output = io.StringIO()
        with (
            redirect_stdout(output),
            self.assertLogs(handler.log, level="INFO") as logs,
        ):
            try:
                run()
            except handler.CollectionError:
                pass
        return [json.loads(line) for line in output.getvalue().splitlines()], logs

    def test_metrics_separate_empty_success_from_failure(self):
        with patch.dict(
            handler.os.environ, {"AWS_LAMBDA_FUNCTION_NAME": "collector-fn"}
        ):
            empty, logs = self.metric_lines(
                lambda: self.collect(Mock(return_value=b'{"data": []}'))
            )
            full, _ = self.metric_lines(lambda: self.collect())
            self.s3.put_object.side_effect = RuntimeError(SECRET)
            failed, _ = self.metric_lines(lambda: self.collect())
        [empty], [full], [failed] = empty, full, failed
        definition = empty["_aws"]["CloudWatchMetrics"][0]
        self.assertEqual(definition["Namespace"], "TheCloudersMBTA/Collector")
        self.assertEqual(definition["Dimensions"], [["FunctionName"]])
        self.assertEqual(
            {metric["Name"] for metric in definition["Metrics"]},
            {"CollectionSucceeded", "EmptyCollection", "RecordsPublished"},
        )
        counts = ("CollectionSucceeded", "EmptyCollection", "RecordsPublished")
        self.assertEqual([empty[name] for name in counts], [1, 1, 0])
        self.assertEqual([full[name] for name in counts], [1, 0, 1])
        self.assertEqual([failed[name] for name in counts], [0, 0, 0])
        self.assertEqual(empty["FunctionName"], "collector-fn")
        self.assertNotIn(SECRET, json.dumps(failed))
        completion = [line for line in logs.output if "collection_complete" in line]
        self.assertIn('"empty": true', completion[0])

    def test_empty_page_is_archived_without_kinesis_call(self):
        self.assertEqual(
            self.collect(Mock(return_value=b'{"data": []}')),
            {"published": 0, "pages": 1},
        )
        self.s3.put_object.assert_called_once()
        self.kinesis.put_records.assert_not_called()

    def test_pagination_resolves_link_forms_and_preserves_scope(self):
        links = [
            {"href": "?page%5Boffset%5D=100&API_KEY=synthetic-other-token"},
            "/vehicles?page%5Boffset%5D=200",
            VEHICLES_URL + "?page%5Boffset%5D=300",
            None,
        ]
        pages = [
            json.dumps({**DOC, "links": {"next": link}}).encode() for link in links
        ]
        fetcher = Mock(side_effect=pages)
        self.assertEqual(self.collect(fetcher), {"published": 4, "pages": 4})
        for offset, call in enumerate(fetcher.call_args_list):
            params = parse_qs(urlsplit(call.args[0]).query)
            self.assertEqual(
                params,
                {
                    "filter[route]": ["Red"],
                    "include": ["route,trip,stop"],
                    "page[limit]": ["100"],
                    "page[offset]": [str(offset * 100)],
                },
            )
        self.assertEqual(
            len({call.kwargs["Key"] for call in self.s3.put_object.call_args_list}), 4
        )

    def test_malicious_conflicting_or_malformed_next_link_is_not_fetched(self):
        for link in (
            "https://other.invalid/vehicles",
            "//user@api-v3.mbta.com/vehicles",
            "/routes",
            "/vehicles?filter[route]=Orange",
            "/vehicles?filter[route]=Red&filter[route]=Red",
            "http://api-v3.mbta.com/vehicles",
            {"href": None},
            [],
        ):
            with self.subTest(link=link):
                fetcher = Mock(
                    return_value=json.dumps({**DOC, "links": {"next": link}}).encode()
                )
                with self.assertRaisesRegex(
                    handler.CollectionError, "Collector pagination"
                ):
                    self.collect(fetcher)
                fetcher.assert_called_once()

    def test_canonical_loop_and_page_ceiling_fail_visibly(self):
        for offset, limit in ((0, 20), (100, 1)):
            with self.subTest(offset=offset, limit=limit):
                link = f"/vehicles?api_key=ignored&page%5Boffset%5D={offset}#ignored"
                fetcher = Mock(
                    return_value=json.dumps({**DOC, "links": {"next": link}}).encode()
                )
                with (
                    patch.object(handler, "MAX_PAGES", limit),
                    self.assertLogs(handler.log, level="INFO") as logs,
                ):
                    with self.assertRaisesRegex(
                        handler.CollectionError, "loop or page limit"
                    ):
                        self.collect(fetcher)
                fetcher.assert_called_once()
                failure = json.loads(logs.output[-1].split(":", 2)[2])
                self.assertEqual(failure["pages_completed"], 1)
                self.assertEqual(failure["records_on_completed_pages"], 1)

    def test_ambiguous_kinesis_request_failure_keeps_archive_and_aborts_poll(self):
        self.kinesis.put_records.side_effect = TimeoutError(SECRET)
        fetcher = Mock(return_value=RAW)
        with self.assertLogs(handler.log, level="INFO") as logs:
            with self.assertRaisesRegex(
                handler.CollectionError, "Collector publish"
            ) as caught:
                self.collect(fetcher)
        self.s3.put_object.assert_called_once()
        self.kinesis.put_records.assert_called_once()
        fetcher.assert_called_once()
        self.assertNotIn(SECRET, "\n".join(logs.output) + str(caught.exception))


class PartialProgressTests(unittest.TestCase):
    def setUp(self):
        self.s3, self.kinesis = Mock(), Mock()

    def failed_run(self, fetcher, context=None):
        """Return the failure log line and the metric line of a failing collection."""
        output = io.StringIO()
        with (
            redirect_stdout(output),
            self.assertLogs(handler.log, level="INFO") as logs,
            patch.object(handler.time, "sleep"),
            self.assertRaises(handler.CollectionError),
        ):
            handler.collect(
                self.s3,
                self.kinesis,
                "bucket",
                "stream",
                SECRET,
                "Red",
                context,
                fetcher,
            )
        [metrics] = [json.loads(line) for line in output.getvalue().splitlines()]
        return json.loads(logs.output[-1].split(":", 2)[2]), metrics

    def page(self, vehicles, next_link=None):
        data = [{**DOC["data"][0], "id": f"v{n}"} for n in range(vehicles)]
        return json.dumps({**DOC, "data": data, "links": {"next": next_link}}).encode()

    def test_records_acknowledged_before_a_failure_are_counted(self):
        full_batch = kinesis_result(*[ACK] * handler.BATCH_SIZE)
        cases = {
            "second batch times out": (
                41,
                [full_batch, TimeoutError(SECRET)],
                handler.BATCH_SIZE,
            ),
            "one record is always throttled": (
                3,
                [kinesis_result(ACK, THROTTLED, ACK)] + [kinesis_result(THROTTLED)] * 3,
                2,
            ),
        }
        for name, (vehicles, outcomes, acknowledged) in cases.items():
            with self.subTest(name):
                self.kinesis.put_records.side_effect = outcomes
                failure, metrics = self.failed_run(
                    Mock(return_value=self.page(vehicles))
                )
                self.assertEqual(failure["stage"], "publish")
                self.assertEqual(failure["records_on_completed_pages"], 0)
                self.assertEqual(
                    failure["records_acknowledged_on_failed_page"], acknowledged
                )
                self.assertEqual(metrics["CollectionSucceeded"], 0)
                self.assertEqual(metrics["RecordsPublished"], acknowledged)

    def test_running_out_of_time_between_pages_fails_visibly(self):
        remaining = [55_000]
        offsets = iter(range(100, 2_000, 100))

        def slow_request(*_args):
            remaining[0] -= 10_000
            return self.page(1, f"/vehicles?page%5Boffset%5D={next(offsets)}"), {}

        context = Mock(
            aws_request_id="request-id",
            get_remaining_time_in_millis=lambda: remaining[0],
        )
        self.kinesis.put_records.return_value = kinesis_result(ACK)
        with patch.object(handler, "request_vehicle_page", slow_request):
            failure, metrics = self.failed_run(handler.fetch, context)
        self.assertEqual(
            failure["reason"], "Insufficient Lambda time for MBTA request and archive"
        )
        self.assertEqual(failure["pages_completed"], 3)
        self.assertEqual(self.s3.put_object.call_count, 3)
        self.assertEqual(metrics["CollectionSucceeded"], 0)
        self.assertEqual(metrics["RecordsPublished"], 3)


class LambdaTests(unittest.TestCase):
    ENV = {
        "RAW_BUCKET": "bucket",
        "STREAM_NAME": "stream",
        "ROUTE_IDS": "Red",
        "API_KEY_PARAMETER": "/test/key",
    }

    def setUp(self):
        self.clients = {service: Mock() for service in ("s3", "ssm", "kinesis")}
        self.clients["ssm"].get_parameter.return_value = {
            "Parameter": {"Value": SECRET, "Type": "SecureString"}
        }
        self.context = Mock(
            aws_request_id="request-id",
            get_remaining_time_in_millis=Mock(return_value=55_000),
        )
        handler.aws_client.cache_clear()
        self.addCleanup(handler.aws_client.cache_clear)
        env = patch.dict(handler.os.environ, self.ENV, clear=True)
        env.start()
        self.addCleanup(env.stop)
        boto = patch(
            "boto3.client", side_effect=lambda service, **kwargs: self.clients[service]
        )
        self.boto = boto.start()
        self.addCleanup(boto.stop)

    def test_sdk_config_client_reuse_secure_parameter_and_fresh_read(self):
        with patch.object(
            handler, "collect", return_value={"published": 0, "pages": 1}
        ) as run:
            for _ in range(2):
                self.assertEqual(
                    handler.lambda_handler({"ignore": SECRET}, self.context)["pages"], 1
                )
        self.assertEqual(self.boto.call_count, 3)
        for call in self.boto.call_args_list:
            service = call.args[0]
            config = call.kwargs["config"]
            self.assertEqual((config.connect_timeout, config.read_timeout), (2, 3))
            self.assertEqual(
                config.retries,
                {
                    "mode": "standard",
                    "total_max_attempts": 1 if service == "kinesis" else 2,
                },
            )
        ssm = self.clients["ssm"].get_parameter
        self.assertEqual(ssm.call_count, 2)
        self.assertEqual(
            ssm.call_args.kwargs, {"Name": "/test/key", "WithDecryption": True}
        )
        run.assert_called_with(
            self.clients["s3"],
            self.clients["kinesis"],
            "bucket",
            "stream",
            SECRET,
            "Red",
            self.context,
        )

    def test_lambda_entry_point_archives_and_publishes_fixture(self):
        self.clients["kinesis"].put_records.return_value = kinesis_result(ACK)
        with (
            patch.object(
                handler.OPENER, "open", return_value=http_response(RAW)
            ) as send,
            patch.object(handler, "utc", return_value=STAMP),
        ):
            self.assertEqual(
                handler.lambda_handler({"dataset": "vehicle"}, self.context),
                {"published": 1, "pages": 1},
            )
        self.assertEqual(send.call_args.args[0].get_header("X-api-key"), SECRET)
        self.assertEqual(self.clients["s3"].put_object.call_args.kwargs["Body"], RAW)
        entry = self.clients["kinesis"].put_records.call_args.kwargs["Records"][0]
        self.assertEqual(json.loads(entry["Data"]), RECORD)
        self.assertEqual(entry["PartitionKey"], "Red")

    def test_ssm_budget_and_invalid_secure_parameter(self):
        self.context.get_remaining_time_in_millis.side_effect = [
            AWS_ADMISSION_MS - 1,
            55_000,
        ]
        ssm = self.clients["ssm"].get_parameter
        ssm.return_value["Parameter"]["Type"] = "String"
        with patch.object(handler, "collect") as run:
            with self.assertRaisesRegex(
                handler.CollectionError, "Insufficient Lambda time for SSM"
            ):
                handler.lambda_handler({}, self.context)
            ssm.assert_not_called()
            with self.assertRaisesRegex(
                handler.CollectionError, "must be a SecureString"
            ):
                handler.lambda_handler({}, self.context)
        run.assert_not_called()

    def test_empty_parameter_uses_anonymous_quota_without_ssm(self):
        self.clients["kinesis"].put_records.return_value = kinesis_result(ACK)
        with (
            patch.dict(handler.os.environ, {"API_KEY_PARAMETER": ""}),
            patch.object(
                handler.OPENER, "open", return_value=http_response(RAW)
            ) as send,
            patch.object(handler, "utc", return_value=STAMP),
            self.assertLogs(handler.log, level="INFO") as logs,
        ):
            self.assertEqual(
                handler.lambda_handler({}, self.context), {"published": 1, "pages": 1}
            )
        self.clients["ssm"].get_parameter.assert_not_called()
        self.assertIsNone(send.call_args.args[0].get_header("X-api-key"))
        self.assertIn('"event": "api_key_not_configured"', "\n".join(logs.output))

    def test_ssm_error_is_redacted_and_empty_route_config_fails_before_aws(self):
        self.clients["ssm"].get_parameter.side_effect = RuntimeError(SECRET)
        with self.assertLogs(handler.log, level="INFO") as logs:
            with self.assertRaisesRegex(
                handler.CollectionError, "Collector ssm"
            ) as caught:
                handler.lambda_handler({}, self.context)
        self.assertNotIn(SECRET, "\n".join(logs.output) + str(caught.exception))
        self.boto.reset_mock()
        with patch.dict(handler.os.environ, {"ROUTE_IDS": "Red,,1"}):
            with self.assertRaisesRegex(handler.CollectionError, "nonempty route IDs"):
                handler.lambda_handler({}, self.context)
        self.boto.assert_not_called()


if __name__ == "__main__":
    unittest.main()
