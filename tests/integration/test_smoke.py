"""使用内存 HTTP 响应验证平台冒烟的判定逻辑。"""

import io
import json
import unittest
from contextlib import redirect_stdout
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from tests.__main__ import main
from tests.integration.smoke import Sample, check, compare_stream, local_service


def response(data, content_type="text/event-stream"):
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    stream = io.BytesIO(body)
    stream.headers = Message()
    stream.headers["Content-Type"] = content_type
    stream.headers["X-Correlation-ID"] = "example"
    return stream


class EmptyCatalogTest(unittest.TestCase):
    def test_missing_stream_header_means_no_capabilities(self):
        with patch("tests.integration.smoke.build_opener") as client:
            client.return_value.open.side_effect = [
                response({"status": "ok", "provider": "local", "auth_required": False}),
                response([]),
            ]
            _, entries, features = local_service(7777)
        self.assertEqual(entries, {})
        self.assertEqual(features, set())

    def test_empty_platform_checks_health_and_catalog_without_invoking_a_model(self):
        paths = []

        def request(req, timeout):
            paths.append(req.selector)
            if req.selector == "/api/health":
                return response({"status": "ok", "provider": "local", "auth_required": False})
            self.assertIn(req.selector, ("/api/v1/catalog", "/agents", "/teams", "/workflows"))
            return response([])

        with (
            patch("tests.integration.smoke.SAMPLES", {}),
            patch("tests.integration.smoke.build_opener") as client,
            redirect_stdout(io.StringIO()) as output,
        ):
            client.return_value.open.side_effect = request
            check(7777)
        self.assertEqual(
            paths, ["/api/health", "/api/v1/catalog", "/agents", "/teams", "/workflows"]
        )
        self.assertIn("0 个 Agent", output.getvalue())


def entry(key, *, kind="agent", path=None):
    prefix = path or f"/api/{key}"
    workflow = kind == "workflow"
    return {
        "id": key,
        "kind": kind,
        "protocol": "events" if workflow else "agui",
        "json_path": prefix,
        "stream_path": prefix + ("/events" if workflow else "/agui"),
    }


def agui_frames(body, chunks):
    ids = {key: body[key] for key in ("runId", "threadId")}
    return [
        {"type": "RUN_STARTED", **ids},
        {"type": "TEXT_MESSAGE_START", "messageId": "reply"},
        *({"type": "TEXT_MESSAGE_CONTENT", "messageId": "reply", "delta": part} for part in chunks),
        {"type": "TEXT_MESSAGE_END", "messageId": "reply"},
        {"type": "RUN_FINISHED", **ids},
    ]


def stream_response(events):
    return response(b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events))


class SmokeTest(unittest.TestCase):
    def test_confirmed_entries_are_independent_of_samples_and_catalog(self):
        for mode, ids in (("smoke", []), ("platform", ["first"])):
            args = ["tests", mode, "--expect-entry", "first", "--expect-entry", "second"]
            samples = {key: Sample("输入", {"ok": True}) for key in ids}
            with (
                self.subTest(mode=mode),
                patch("sys.argv", args),
                patch("tests.integration.smoke.SAMPLES", samples),
                patch("tests.integration.smoke.build_opener") as client,
                patch("tests.__main__.pnpm_test") as browser,
                self.assertRaisesRegex(SystemExit, "缺少预期入口.*second"),
            ):
                send = client.return_value.open
                send.side_effect = [
                    response({"status": "ok", "provider": "local", "auth_required": False}),
                    response([entry(key) for key in ids]),
                ]
                main()
            self.assertEqual(send.call_count, 2)
            browser.assert_not_called()

    def test_all_targets_must_be_safe_before_first_post(self):
        def uncertain(get):
            raise RuntimeError("private-address")

        for safety in (None, lambda get: False, lambda get: None, uncertain):
            with (
                self.subTest(safety=safety),
                patch("tests.integration.smoke.build_opener") as client,
                patch(
                    "tests.integration.smoke.SAMPLES",
                    {
                        "read": Sample("查", {}, safety="read-only"),
                        "write": Sample("写", {}, safety=safety),
                    },
                ),
                self.assertRaisesRegex(RuntimeError, "write.*隔离") as failure,
            ):
                send = client.return_value.open
                send.side_effect = [
                    response({"status": "ok", "provider": "local", "auth_required": False}),
                    response([entry("read"), entry("write")]),
                    response([{"id": "read"}, {"id": "write"}]),
                    response([]),
                    response([]),
                ]
                check(7777)
            self.assertNotIn("private-address", str(failure.exception))
            self.assertTrue(all(call.args[0].data is None for call in send.call_args_list))

    def test_slow_run_budget_applies_to_posts_only(self):
        for explicit, expected in ((None, 10), (45, 45)):
            with (
                self.subTest(seconds=explicit),
                patch("tests.integration.smoke.build_opener") as client,
            ):
                send = client.return_value.open
                send.side_effect = [
                    response({"status": "ok", "provider": "local", "auth_required": False}),
                    response([entry("probe")]),
                    response({}),
                    response({}),
                    response([]),
                ]
                options = {} if explicit is None else {"run_timeout": explicit}
                request = local_service(7777, **options)[0]
                for path, body in (("/api/probe", {}), ("/api/probe/agui", {}), ("/agents", None)):
                    request(path, body).close()
                self.assertEqual(
                    [call.kwargs["timeout"] for call in send.call_args_list],
                    [10, 10, expected, expected, 10],
                )

    def test_requires_matching_run_thread_and_message_even_without_response_header(self):
        sample = Sample("输入", {"ok": True})

        def verify(change):
            def request(path, payload):
                frames = agui_frames(payload, ['{"ok":true}'])
                change(frames)
                return stream_response(frames)

            return compare_stream(request, "/api/probe/agui", sample, sample.expected, False)

        for change in (
            lambda frames: frames[0].pop("runId"),
            lambda frames: frames[0].update(runId="other"),
            lambda frames: frames[-1].pop("threadId"),
            lambda frames: frames[2].update(threadId="other"),
            lambda frames: frames.pop(1),
            lambda frames: frames[2].update(messageId="other"),
            lambda frames: frames.pop(-2),
            lambda frames: frames.insert(2, {"type": "STEP_STARTED", "stepName": "x"}),
        ):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                verify(change)

        def fail(**ids):
            event = {"type": "RUN_ERROR", "code": "RUN_TIMEOUT", **ids}
            verify(lambda frames: frames.insert(1, event))

        with self.assertRaisesRegex(RuntimeError, "RUN_TIMEOUT"):
            fail()
        for field in ("runId", "threadId"):
            with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, field + " 不匹配"):
                fail(**{field: "other"})

    def test_unicode_catalog_paths_are_encoded_once_for_http(self):
        item = entry("probe", path="/api/摘要")
        with patch("tests.integration.smoke.build_opener") as client:
            send = client.return_value.open
            send.side_effect = [
                response({"status": "ok", "provider": "local", "auth_required": False}),
                response([item]),
                response({}),
                response({}),
            ]
            request, entries, _ = local_service(7777)
            for key, suffix in (("json_path", ""), ("stream_path", "/agui")):
                url = entries["probe"][key]
                self.assertEqual(url, "/api/摘要" + suffix)
                with request(url, {"text": "合成输入"}):
                    self.assertEqual(
                        send.call_args.args[0].selector, "/api/%E6%91%98%E8%A6%81" + suffix
                    )

    def run_probe(self, *, extra_event=None, ids=("probe", "custom"), preflight=False):
        def isolated(get):
            with get("/target") as status:
                return json.load(status) == {"isolated": True}

        samples = {
            "probe": Sample("首个输入", {"value": "首个输入"}, safety="read-only"),
            "custom": Sample(
                "额外输入", {"value": "额外输入"}, "/custom", "/custom/agui", safety=isolated
            ),
        }

        def request(req, timeout):
            if req.selector == "/api/health":
                return response({"status": "ok", "provider": "local", "auth_required": False})
            if req.selector == "/api/v1/catalog":
                return response(
                    [entry(key, path="/custom" if key == "custom" else None) for key in ids]
                    if ids is not None
                    else {}
                )
            if req.selector in ("/teams", "/workflows"):
                return response([])
            if req.selector == "/agents":
                return response([{"id": agent_id} for agent_id in ids] if ids is not None else {})
            if req.selector == "/target":
                self.assertIsNone(req.data)
                return response({"isolated": True})
            self.assertFalse(preflight)
            self.assertIn(
                req.selector,
                ("/api/probe", "/api/probe/agui", "/custom", "/custom/agui"),
            )
            body = json.loads(req.data)
            streaming = req.selector.endswith("/agui")
            text = body["messages"][0]["content"] if streaming else body["text"]
            result = {"value": text}
            if not streaming:
                return response(result)
            data = json.dumps(result)
            events = agui_frames(body, [data[:5], data[5:]])
            if extra_event == "RUN_FINISHED":
                events.append(events[-1])
            elif extra_event:
                events.insert(2, {"type": extra_event})
            return stream_response(events)

        with (
            patch("tests.integration.smoke.SAMPLES", samples),
            patch("tests.integration.smoke.build_opener") as client,
            redirect_stdout(io.StringIO()),
        ):
            send = client.return_value.open
            send.side_effect = request
            if preflight:
                with patch(
                    "sys.argv", ["tests", "smoke", "--expect-entry", "custom", "--preflight"]
                ):
                    self.assertEqual(main(), 0)
            else:
                check(7777)
            self.assertIn("/target", [call.args[0].selector for call in send.call_args_list])
            self.assertEqual(
                sum(call.args[0].data is not None for call in send.call_args_list),
                0 if preflight else 4,
            )

    def test_complete_streams_pass(self):
        self.run_probe()
        self.run_probe(preflight=True)

    def test_registered_agents_must_match_acceptance_cases(self):
        for ids, reason in (
            (("probe", "custom", "uncovered"), "未配置验收样例.*uncovered"),
            (("probe",), "未找到.*custom"),
            ((), "未找到.*custom"),
            (("probe", "probe"), "重复.*probe"),
            (None, "有效的 Agent 列表"),
            (("",), "无效的 Agent ID"),
        ):
            with self.subTest(ids=ids), self.assertRaisesRegex(RuntimeError, reason):
                self.run_probe(ids=ids)

    def test_run_error_cannot_be_cancelled_by_a_later_finish(self):
        with self.assertRaisesRegex(RuntimeError, "RUN_ERROR"):
            self.run_probe(extra_event="RUN_ERROR")

    def test_repeated_stream_markers_are_rejected(self):
        for marker in ("RUN_STARTED", "RUN_FINISHED"):
            with (
                self.subTest(marker=marker),
                self.assertRaisesRegex(RuntimeError, "重复"),
            ):
                self.run_probe(extra_event=marker)


class WorkflowSmokeTest(unittest.TestCase):
    def test_interleaved_step_ids_and_multiline_frames(self):
        def verify(steps, *, end_id="run"):
            events = [
                {"type": "RUN_STARTED", "runId": "run"},
                *steps,
                {"type": "TEXT_MESSAGE_CONTENT", "delta": '{"ok":true}'},
                {"type": "RUN_FINISHED", "runId": end_id},
            ]
            frames = [
                b"\r\n".join(
                    b"data: " + line for line in json.dumps(event, indent=2).encode().splitlines()
                )
                for event in events
            ]
            stream = response(b"\r\n\r\n: ping\r\n\r\n".join(frames))
            stream.headers["X-Run-ID"] = "run"
            sample = Sample("处理", {"ok": True})
            return compare_stream(
                lambda *args: stream, "/api/pipe/events", sample, sample.expected, True
            )

        a = {"type": "STEP_STARTED", "stepId": "s1", "stepName": "prepare"}
        b = {**a, "stepId": "s2"}
        done_a = {**a, "type": "STEP_FINISHED"}
        done_b = {**b, "type": "STEP_FINISHED"}
        self.assertEqual(verify([a, b, done_b, done_a]), 1)
        for invalid in (
            [a, done_b],
            [a, a, done_a, done_a],
            [a, done_a, a, done_a],
            [a, {**done_a, "stepName": "different"}],
            [a, {"type": "STEP_FINISHED", "stepName": "prepare"}],
            [{**a, "stepId": "private"}, {**done_a, "stepId": "private"}],
        ):
            with self.subTest(steps=invalid), self.assertRaisesRegex(RuntimeError, "步骤"):
                verify(invalid)
        with self.assertRaisesRegex(RuntimeError, "runId"):
            verify([a, done_a], end_id="different")

    def run_flow(self, *, mismatch=False, step="prepare", reversed_steps=False, declared=False):
        calls = []

        def request(req, timeout):
            if req.selector == "/api/health":
                return response({"status": "ok", "provider": "local", "auth_required": False})
            if req.selector == "/api/v1/catalog":
                catalog = response([entry("pipe", kind="workflow")])
                if declared:
                    catalog.headers["X-Stream-Features"] = "keepalive, step-id"
                return catalog
            if req.selector in ("/agents", "/teams"):
                return response([])
            if req.selector == "/workflows":
                return response([] if mismatch else [{"id": "pipe"}])
            calls.append(req.selector)
            self.assertEqual(json.loads(req.data), {"text": "处理", "mode": "first"})
            if req.selector == "/api/pipe":
                return response({"ok": True})
            events = [
                {"type": "RUN_STARTED", "runId": "pipe-1"},
                {"type": "STEP_STARTED", "stepName": step},
                {"type": "STEP_FINISHED", "stepName": step},
                {"type": "TEXT_MESSAGE_CONTENT", "delta": '{"ok":true}'},
                {"type": "RUN_FINISHED", "runId": "pipe-1"},
            ]
            if reversed_steps:
                events[1], events[2] = events[2], events[1]
            return stream_response(events)

        sample = Sample(
            "处理", {"ok": True}, fields={"mode": "first"}, steps=("prepare",), safety="read-only"
        )
        with (
            patch("tests.integration.smoke.SAMPLES", {"pipe": sample}),
            patch("tests.integration.smoke.build_opener") as client,
            redirect_stdout(io.StringIO()),
        ):
            client.return_value.open.side_effect = request
            check(7777)
        self.assertEqual(calls, ["/api/pipe", "/api/pipe/events"])

    def test_workflow_receives_the_same_fields_over_both_protocols(self):
        self.run_flow()

    def test_declared_step_ids_cannot_all_be_omitted(self):
        with self.assertRaisesRegex(RuntimeError, "步骤标识"):
            self.run_flow(declared=True)

    def test_workflow_rejects_mixed_protocols_and_early_or_duplicate_results(self):
        sample = Sample("处理", {"ok": True})
        content = {"type": "TEXT_MESSAGE_CONTENT", "delta": '{"ok":true}'}
        start = {"type": "STEP_STARTED", "stepName": "read"}
        end = {**start, "type": "STEP_FINISHED"}
        for middle in (
            [start, content, end],
            [content, start, end],
            [content, {**content, "delta": " "}],
            [{**content, "messageId": "other"}],
            [{"type": "TEXT_MESSAGE_START", "messageId": "m"}, content],
        ):
            stream = stream_response(
                [
                    {"type": "RUN_STARTED", "runId": "one"},
                    *middle,
                    {"type": "RUN_FINISHED", "runId": "one"},
                ]
            )
            with self.subTest(middle=middle), self.assertRaises(RuntimeError):
                compare_stream(
                    lambda *args, reply=stream: reply, "/events", sample, sample.expected, True
                )

    def test_missing_native_registration_and_wrong_steps_fail(self):
        with self.assertRaisesRegex(RuntimeError, "原生"):
            self.run_flow(mismatch=True)
        with self.assertRaisesRegex(RuntimeError, "步骤"):
            self.run_flow(step="wrong")
        with self.assertRaisesRegex(RuntimeError, "步骤"):
            self.run_flow(reversed_steps=True)


class ShortOutputTest(unittest.TestCase):
    def test_sample_rejects_callbacks_before_any_request(self):
        with self.assertRaisesRegex(TypeError, "expected"):
            Sample("输入", lambda result: False)

    def run_flag(self, chunks, site=None, *, value=True):
        result = {"ok": True}

        def request(req, timeout):
            if site and req.selector in site:
                return response(*site[req.selector])
            if req.selector == "/api/health":
                return response({"status": "ok", "provider": "local", "auth_required": False})
            if req.selector == "/api/v1/catalog":
                return response([entry("flag")])
            if req.selector in ("/teams", "/workflows"):
                return response([])
            if req.selector == "/agents":
                return response([{"id": "flag"}])
            if req.selector == "/api/flag":
                return response({"ok": value})
            self.assertEqual(req.selector, "/api/flag/agui")
            return stream_response(agui_frames(json.loads(req.data), chunks))

        with (
            patch(
                "tests.integration.smoke.SAMPLES",
                {"flag": Sample("检查", result, safety="read-only")},
            ),
            patch("tests.integration.smoke.build_opener") as client,
            redirect_stdout(io.StringIO()),
        ):
            client.return_value.open.side_effect = request
            check(7777, check_page=site is not None)

    def test_one_complete_delta_is_as_valid_as_two(self):
        self.run_flag(['{"ok":true}'])
        self.run_flag(['{"ok":', "true}"])

    def test_incomplete_or_different_output_still_fails(self):
        for chunks in ([], [""], [None], ['{"ok":'], ['{"ok":false}'], ['{"ok":1}']):
            with (
                self.subTest(chunks=chunks),
                self.assertRaisesRegex(RuntimeError, "流式内容"),
            ):
                self.run_flag(chunks)

    def test_numeric_result_cannot_replace_a_boolean_in_both_protocols(self):
        with self.assertRaisesRegex(RuntimeError, "验收样例"):
            self.run_flag(['{"ok":1}'], value=1)

    def test_page_requires_the_built_entry_and_its_real_chunks(self):
        chunks = [f"/home/assets/{name}-a1B2.js" for name in ("react", "antd", "contracts")]
        app = '<meta name="application-name" content="Agno Agent Workbench">'
        html = (
            f'<title>自定义页面标题</title>{app}<div id="root"></div>'
            '<script type="module" src="/home/index.js"></script>'
            '<link rel="stylesheet" href="/home/index.css">'
        )
        links = "".join(f'<link rel="modulepreload" href="{path}">' for path in chunks)
        imports = "".join(f'import ".{path[5:]}";' for path in chunks)
        js = "text/javascript"
        site = {
            "/home/index.html": ((html + links).encode(), "text/html"),
            "/home/index.js": (imports.encode(), js),
            "/home/index.css": (b"body{margin:0}", "text/css"),
            **{path: (b"export{}", js) for path in chunks},
        }
        self.run_flag(['{"ok":true}'], site)
        reordered = html.replace(
            app, '<meta content="Agno Agent Workbench" name="application-name">'
        )
        self.run_flag(
            ['{"ok":true}'],
            {**site, "/home/index.html": ((reordered + links).encode(), "text/html")},
        )
        for invalid in (
            html.replace(app, ""),
            html.replace(app, f"<!-- {app} -->"),
            html.replace("Agno Agent Workbench", "Other application"),
            html.replace('id="root"', 'id="other"'),
            html.replace('src="/home/index.js"', 'src="/home/other.js"'),
            html.replace('href="/home/index.css"', 'href="/home/other.css"'),
            html.replace(
                '<script type="module" src="/home/index.js"></script>',
                '<link rel="modulepreload" href="/home/index.js">',
            ),
            html.replace('rel="stylesheet"', 'rel="preload" as="style"'),
        ):
            with (
                self.subTest(entry=invalid),
                self.assertRaisesRegex(RuntimeError, "调试台"),
            ):
                page = {
                    **site,
                    "/home/index.html": ((invalid + links).encode(), "text/html"),
                }
                self.run_flag(['{"ok":true}'], page)
        for path, data, mime in (
            ("/home/index.html", html.encode(), "text/html"),
            ("/home/index.js", b'import "./assets/stale.js"', js),
            ("/home/index.css", b"body{}", "text/plain"),
            (chunks[0], b"<html>not found</html>", js),
            (chunks[1], b"x", js),
            (chunks[2], b"export{}", "text/html"),
        ):
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                self.run_flag(['{"ok":true}'], {**site, path: (data, mime)})


class PlatformTest(unittest.TestCase):
    def test_explicit_run_timeout_is_passed_to_both_acceptance_layers(self):
        with (
            patch("sys.argv", ["tests", "platform", "--run-timeout", "45"]),
            patch("tests.__main__.check") as probe,
            patch("tests.__main__.shutil.which", return_value="pnpm"),
            patch("tests.__main__.subprocess.run") as run,
        ):
            run.return_value.returncode = 0
            self.assertEqual(main(), 0)
            probe.assert_called_once_with(7777, check_page=False, run_timeout=45)
            self.assertEqual(run.call_args.kwargs["env"]["AGENT_TEST_RUN_TIMEOUT"], "45")

    def test_timeouts_are_distinct_from_unreachable_service_and_never_retried(self):
        for error, message in (
            (TimeoutError(), "等待.*超时.*未确认"),
            (URLError(TimeoutError()), "等待.*超时.*未确认"),
            (URLError(ConnectionRefusedError()), "端口未就绪"),
            (HTTPError("", 504, "private", {}, None), "504.*未确认"),
            (HTTPError("", 504, "private", {"X-Error-Code": "RUN_TIMEOUT"}, None), "RUN_TIMEOUT"),
        ):
            with (
                self.subTest(message=message),
                patch("sys.argv", ["tests", "smoke"]),
                patch("tests.__main__.check", side_effect=error) as probe,
                self.assertRaisesRegex(SystemExit, message) as failure,
            ):
                main()
            self.assertNotIn("private", str(failure.exception))
            probe.assert_called_once()

    def test_missing_frontend_tests_cannot_pass_as_a_partial_run(self):
        with (
            patch("sys.argv", ["tests", "platform", "--check-page"]),
            patch("tests.__main__.check"),
            patch("tests.__main__.shutil"),
            patch("tests.__main__.subprocess") as process,
            patch("tests.__main__.ROOT", Path(__file__).parent),
            self.assertRaisesRegex(SystemExit, "缺少联调用例"),
        ):
            main()
        process.run.assert_not_called()

    def test_deployed_browser_is_required_only_for_platform_with_check_page(self):
        for mode, flags in (
            ("smoke", ["--check-page"]),
            ("platform", []),
            ("platform", ["--check-page"]),
            ("platform", ["--screenshots"]),
        ):
            with (
                self.subTest(mode=mode, flags=flags),
                patch("sys.argv", ["tests", mode, "--port", "8177", *flags]),
                patch("tests.__main__.check") as probe,
                patch("tests.__main__.shutil") as tools,
                patch("tests.__main__.subprocess") as process,
            ):
                tools.which.return_value = "pnpm"
                run = process.run
                run.return_value.returncode = 1
                status = main()
                probe.assert_called_once_with(8177, check_page=bool(flags))
                if mode == "smoke":
                    run.assert_not_called()
                    self.assertEqual(status, 0)
                    continue
                self.assertEqual(status, 1)
                command = run.call_args.args[0]
                self.assertIn("--no-file-parallelism", command)
                self.assertIn("tests/Workbench.live.test.tsx", command)
                self.assertEqual("tests/Workbench.deployed.test.ts" in command, bool(flags))
                self.assertEqual("--silent=false" in command, bool(flags))
                self.assertEqual(run.call_args.kwargs["env"]["AGENT_TEST_PORT"], "8177")
                self.assertEqual(
                    run.call_args.kwargs["env"]["AGENT_TEST_SCREENSHOTS"],
                    "1" if "--screenshots" in flags else "",
                )
