import os
import runpy
from unittest.mock import patch

import psycopg
import sentry_sdk
from django.test import SimpleTestCase
from kombu import Connection
from sentry_sdk.transport import Transport

from config.plugins import sentry


PASSWORD = "dummy-password"

# Nothing listens on port 1, so connections to it are refused.
HOST, PORT = "127.0.0.1", 1


class MemoryTransport(Transport):
    """Keeps events in memory, so that nothing is sent."""

    def __init__(self):
        super().__init__()
        self.events = []

    def capture_envelope(self, envelope):
        self.events.append(envelope.get_event())


class SentryTests(SimpleTestCase):
    def capture(self, connect):
        """
        Return the event for the error `connect` raises, built with the
        service's options.
        """

        # Run the plugin with a dummy DSN to get the options it passes.
        dsn = {"SENTRY_DSN_KEY": "https://public@sentry.invalid/1"}
        with patch.dict(os.environ, dsn), patch("sentry_sdk.init") as init:
            runpy.run_path(sentry.__file__)

        transport = MemoryTransport()
        options = {
            **init.call_args.kwargs,
            "transport": transport,
            # Integrations would patch Django and Celery for later tests.
            "integrations": [],
            "default_integrations": False,
        }
        client = sentry_sdk.Client(*init.call_args.args, **options)

        with sentry_sdk.isolation_scope() as scope:
            scope.set_client(client)
            # `assertRaises` would clear the traceback the event is built from.
            try:
                connect()
            except Exception as exc:
                sentry_sdk.capture_exception(exc)
            else:
                self.fail("The connection did not fail.")

        event, = transport.events
        return event

    def assertScrubbed(self, event, function, name):
        """
        Check that `name` is filtered in the frames of `function`, and that
        the password is nowhere else in the event.
        """

        values = [
            frame["vars"][name]
            for exception in event["exception"]["values"]
            for frame in exception["stacktrace"]["frames"]
            if frame["function"] == function and name in frame["vars"]
        ]

        # Without the variable, the event would not show it is filtered.
        self.assertTrue(values)
        for value in values:
            if isinstance(value, dict):
                value = value["password"]
            self.assertEqual(value, "[Filtered]")
        self.assertNotIn(PASSWORD, str(event))

    def test_broker_password_is_scrubbed(self):
        broker = Connection(
            hostname=HOST,
            port=PORT,
            userid="guest",
            password=PASSWORD,
            transport="pyamqp",
        )

        event = self.capture(broker.transport.establish_connection)

        self.assertScrubbed(event, "establish_connection", "opts")

    def test_postgres_password_is_scrubbed(self):
        event = self.capture(
            lambda: psycopg.connect(
                host=HOST, port=PORT, user="postgres", password=PASSWORD
            )
        )

        self.assertScrubbed(event, "connect", "conninfo")
