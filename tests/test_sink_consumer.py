import json

from confluent_kafka import TopicPartition

from smt_trace.sink.consumer import LakeSink

TELEMETRY = "smt.telemetry.reflow"


class FakeMessage:
    def __init__(self, topic: str, partition: int, offset: int, sample_ts: str) -> None:
        self._topic, self._partition, self._offset = topic, partition, offset
        self._value = json.dumps({"sample_ts_utc": sample_ts}).encode()

    def topic(self):
        return self._topic

    def partition(self):
        return self._partition

    def offset(self):
        return self._offset

    def timestamp(self):
        return (1, 1700000000000)

    def key(self):
        return b"SMT-03"

    def value(self):
        return self._value


class FakeConsumer:
    def __init__(self) -> None:
        self.commits: list[list[TopicPartition]] = []

    def commit(self, offsets, asynchronous):
        assert asynchronous is False
        self.commits.append(offsets)


class FakeS3:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.objects: dict[str, bytes] = {}

    def put_object(self, Bucket, Key, Body):  # noqa: N803 (boto3 argument names)
        if self.fail:
            raise ConnectionError("rustfs down")
        self.objects[Key] = Body


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def filled_sink(s3, consumer, clock=None, **kwargs) -> LakeSink:
    sink = LakeSink(consumer, s3, "smt-lake", clock=clock or FakeClock(), **kwargs)
    sink.add(FakeMessage(TELEMETRY, 1, 40, "2026-01-05T12:59:58Z"))
    sink.add(FakeMessage(TELEMETRY, 1, 41, "2026-01-05T13:00:00Z"))
    sink.add(FakeMessage(TELEMETRY, 0, 7, "2026-01-05T13:00:02Z"))
    return sink


def test_failed_upload_commits_nothing_and_keeps_buffer():
    consumer = FakeConsumer()
    sink = filled_sink(FakeS3(fail=True), consumer)

    result = sink.flush()

    assert not result.success
    assert consumer.commits == []
    assert len(sink.records) == 3


def test_success_commits_next_offset_per_partition_after_upload():
    consumer, s3 = FakeConsumer(), FakeS3()
    sink = filled_sink(s3, consumer)

    result = sink.flush()

    assert result.success
    assert result.data == {"files": 3, "rows": 3}
    assert len(s3.objects) == 3
    [committed] = consumer.commits
    assert [(tp.topic, tp.partition, tp.offset) for tp in committed] == [
        (TELEMETRY, 0, 8),
        (TELEMETRY, 1, 42),
    ]
    assert sink.records == []


def test_flush_is_due_on_row_count():
    sink = filled_sink(FakeS3(), FakeConsumer(), max_rows=3)
    assert sink.due()


def test_flush_is_due_on_age():
    clock = FakeClock()
    sink = filled_sink(FakeS3(), FakeConsumer(), clock=clock, max_age_s=30)
    assert not sink.due()
    clock.now = 30
    assert sink.due()


def test_empty_buffer_is_never_due_and_flush_commits_nothing():
    consumer = FakeConsumer()
    sink = LakeSink(consumer, FakeS3(), "smt-lake")
    assert not sink.due()
    assert sink.flush().success
    assert consumer.commits == []


def test_revoke_drops_only_that_partition():
    sink = filled_sink(FakeS3(), FakeConsumer())
    sink.drop([TopicPartition(TELEMETRY, 1)])
    assert [(r.partition, r.offset) for r in sink.records] == [(0, 7)]
