from faxjob.printer_win import classify_job, job_status_text, watch_job


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def run(seq, timeout=60):
    clock = FakeClock()
    it = iter(seq)
    last = [None]

    def get_job(printer, job_id):
        try:
            last[0] = next(it)
        except StopIteration:
            pass
        return last[0]

    return watch_job("FAX", 5, timeout, poll=3, get_job=get_job, sleep=clock.sleep, clock=clock)


def test_classify():
    assert classify_job(None) == "done"
    assert classify_job({"Status": 0x10}) == "wait"
    assert classify_job({"Status": 0x80}) == "done"
    assert classify_job({"Status": 0x2}) == "bad"


def test_job_gone_means_done():
    state, detail = run([{"Status": 0x8}, {"Status": 0x10}, None])
    assert state == "done" and "消えました" in detail


def test_stuck_in_queue_times_out():
    state, detail = run([{"Status": 0x10, "TotalPages": 3, "PagesPrinted": 0}], timeout=30)
    assert state == "timeout" and "残っています" in detail and "0/3" in detail


def test_persistent_error_is_bad():
    state, detail = run([{"Status": 0x2 | 0x10, "pStatus": ""}], timeout=600)
    assert state == "bad" and "エラー" in detail


def test_brief_error_then_gone_is_done():
    state, _ = run([{"Status": 0x2}, None])
    assert state == "done"


def test_status_text():
    assert job_status_text(0) == "待機中"
    assert "オフライン" in job_status_text(0x20)
