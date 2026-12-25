import io
import json
import logging
from unittest.mock import Mock, patch

import requests
from django.http import HttpResponseRedirect
from django.test import Client, SimpleTestCase, override_settings
from django.urls import path

from structured_logging import JsonFormatter


MARKER = "adm68-private-marker"
TASK_ID = "ba0f7139-63bd-4eee-adcb-fb756ad6ed06"


def fail_view(request):
    raise ValueError(MARKER)


urlpatterns = [
    path("redirect/", lambda request: HttpResponseRedirect("/"), name="redirect"),
    path("error/", fail_view, name="explode"),
]


def capture(logger, service):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter(service))
    return stream, patch.multiple(
        logger, handlers=[handler], propagate=False, level=logging.DEBUG, disabled=False,
    )


class StructuredLoggingTests(SimpleTestCase):
    def test_zvonok_failures_keep_status_without_request_data(self):
        from core.services import zvonok_service

        stream, logger_patch = capture(zvonok_service.logger, "web")
        response = Mock(status_code=429, text=MARKER)
        response.raise_for_status.side_effect = requests.HTTPError(MARKER, response=response)
        with logger_patch, patch.object(zvonok_service.requests, "get", return_value=response):
            self.assertIsNone(zvonok_service.poll_zvonok_status(MARKER))

        record = json.loads(stream.getvalue())
        self.assertEqual((record["event"], record["operation"], record["upstream_status"], record["error_type"]), (
            "zvonok_api_failure", "poll", 429, "HTTPError",
        ))
        self.assertNotIn(MARKER, stream.getvalue())

    def test_zvonok_connection_failure_has_no_upstream_status(self):
        from core.services import zvonok_service

        stream, logger_patch = capture(zvonok_service.logger, "web")
        with logger_patch, patch.object(zvonok_service.requests, "get", side_effect=requests.Timeout(MARKER)):
            self.assertIsNone(zvonok_service.poll_zvonok_status(MARKER))

        record = json.loads(stream.getvalue())
        self.assertEqual((record["operation"], record["upstream_status"], record["error_type"]), (
            "poll", None, "Timeout",
        ))
        self.assertNotIn(MARKER, stream.getvalue())

    def test_zvonok_initiate_failure_keeps_status_without_response_body(self):
        from core.services import zvonok_service

        stream, logger_patch = capture(zvonok_service.logger, "web")
        response = Mock(status_code=400, text=MARKER)
        response.raise_for_status.side_effect = requests.HTTPError(MARKER, response=response)
        with logger_patch, patch.object(zvonok_service.requests, "post", return_value=response):
            result = zvonok_service.initiate_zvonok_verification(MARKER)

        self.assertEqual(result["status"], "error")
        record = json.loads(stream.getvalue())
        self.assertEqual((record["operation"], record["upstream_status"], record["error_type"]), (
            "initiate", 400, "HTTPError",
        ))
        self.assertNotIn(MARKER, stream.getvalue())

    @override_settings(
        ROOT_URLCONF=__name__,
        MIDDLEWARE=["Putevka.utils.request_logging.RequestLoggingMiddleware"],
    )
    def test_http_results_and_request_id(self):
        stream, logger_patch = capture(logging.getLogger("http_access"), "web")
        client = Client(raise_request_exception=False)
        with logger_patch:
            for url, status, route in [
                ("/redirect/", 302, "redirect"),
                ("/private/", 404, None),
                ("/error/", 500, "explode"),
            ]:
                response = client.post(url + "?param=" + MARKER, {"body": MARKER}, HTTP_X_REQUEST_ID=MARKER)
                record = json.loads(stream.getvalue().splitlines()[-1])
                self.assertEqual((response.status_code, record["status"], record["route"]), (status, status, route))
                self.assertEqual(record["request_id"], response.headers["X-Request-ID"])
                self.assertNotEqual(record["request_id"], MARKER)
                self.assertGreaterEqual(record["duration_ms"], 0)
        self.assertEqual(len(stream.getvalue().splitlines()), 3)
        self.assertNotIn(MARKER, stream.getvalue())

    def test_worker_results_exclude_payload_and_errors(self):
        from ai_service import worker as ai
        from telegram_service import worker as telegram

        ai_stream, ai_patch = capture(ai.logger, "ai-worker")
        telegram_stream, telegram_patch = capture(telegram.logger, "telegram-service")
        with ai_patch, telegram_patch:
            for execution_fails, report_fails, expected in [
                (False, False, "success"),
                (True, False, "task_error"),
                (False, True, "report_error"),
                (True, True, "report_error"),
            ]:
                with self.subTest(execution_fails=execution_fails, report_fails=report_fails):
                    ai_client, telegram_client = Mock(), Mock()
                    ai_client.claim.return_value = {"id": TASK_ID, "type": "interview_transcription"}
                    task_error = ValueError(MARKER) if execution_fails else None
                    if report_fails:
                        for client in (ai_client, telegram_client):
                            report = client.fail if execution_fails else client.complete
                            report.side_effect = ValueError(MARKER)
                    with (
                        patch.object(ai, "execute_task", side_effect=task_error, return_value={}),
                        patch.object(telegram, "send_message", side_effect=task_error),
                    ):
                        self.assertTrue(ai.run_once(ai_client))
                        telegram.process_outgoing_task(
                            telegram_client, {}, {"id": TASK_ID, "chat_id": MARKER, "text": MARKER},
                        )
                    for stream in (ai_stream, telegram_stream):
                        record = json.loads(stream.getvalue().splitlines()[-1])
                        self.assertEqual((record["event"], record["result"], record["task_id"]), (
                            "task_finished", expected, TASK_ID,
                        ))
                        self.assertNotIn(MARKER, stream.getvalue())

    def test_telegram_submission_uses_update_id(self):
        from telegram_service import worker
        from telegram_service.telegram_runtime import UsersBot
        from telebot import TeleBot

        message = Mock(json={"message_id": 987, "text": MARKER})
        updates = [Mock(update_id=123, message=message)]
        with patch.object(TeleBot, "process_new_updates"):
            UsersBot.__new__(UsersBot).process_new_updates(updates)

        bot, client = Mock(), Mock()
        bot.message_handler.return_value = lambda callback: callback(message)
        stream, logger_patch = capture(worker.logger, "telegram-service")
        with logger_patch:
            worker.run_update_polling(client, bot)

        self.assertEqual(client.submit_update.call_args.args[0]["update_id"], 123)
        record = json.loads(stream.getvalue().splitlines()[0])
        self.assertEqual((record["task_type"], record["task_id"]), ("telegram_update", 123))
        self.assertNotIn(MARKER, stream.getvalue())
