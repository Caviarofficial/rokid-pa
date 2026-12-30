"""One bounded retry per run, solely around model HTTP generation, never tools."""
import time
from threading import Lock
import httpx


class RequestBudget:
    def __init__(self, check=None, seconds=90):
        self.started = time.monotonic()
        self.seconds, self.check = seconds, check
        self.retried = False
        self.events = []
        self.lock = Lock()

    def before_request(self, request):
        if self.check:
            self.check()
        remaining = self.seconds - (time.monotonic() - self.started)
        if remaining <= 0:
            raise ValueError('run_budget_exhausted')
        request.extensions['timeout'] = {key: min(25, remaining) for key in ('connect', 'read', 'write', 'pool')}

    def may_retry(self, delay=0):
        with self.lock:
            if self.retried or delay > 1 or time.monotonic() - self.started + delay + 1 >= self.seconds:
                return False
            self.retried = True
            return True


class ModelTransport(httpx.BaseTransport):
    def __init__(self, budget, transport=None):
        self.budget = budget
        self.transport = transport or httpx.HTTPTransport(retries=0)

    def handle_request(self, request):
        request.read()  # Non-streaming model input must be replayable after a transport failure.
        for attempt in range(2):
            self.budget.before_request(request)
            response = None
            try:
                response = self.transport.handle_request(request)
                response.read()  # Include read failures in this boundary, before the graph executes tools.
            except (httpx.TimeoutException, httpx.NetworkError) as error:
                if response is not None:
                    response.close()
                self.budget.events.append({'kind': type(error).__name__, 'retry': attempt == 0})
                if attempt == 0 and self.budget.may_retry():
                    continue
                raise
            self.budget.events.append({'status': response.status_code})
            delay = 0
            if response.status_code == 429:
                try:
                    delay = max(0, float(response.headers.get('retry-after', '0')))
                except ValueError:
                    delay = 2  # Respect unparsed/long retry windows by returning the failure.
            if (attempt == 0 and response.status_code in {408, 429, 500, 502, 503, 504}
                    and self.budget.may_retry(delay)):
                response.close()
                if delay:
                    time.sleep(delay)
                continue
            return response

    def close(self):
        self.transport.close()
