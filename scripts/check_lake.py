"""Verify the lake after a replay: the sink caught up, every Kafka offset is in a Parquet file,
CDC ids match OLTP, and the recipe history is complete.

Usage: `uv run --env-file .env python scripts/check_lake.py [--wait 180]`
"""

import argparse
import json
import re
import sys
import time
from collections import defaultdict

import pyarrow as pa
import pyarrow.parquet as pq
from confluent_kafka import Consumer, TopicPartition
from psycopg import sql

from smt_trace.common.config import kafka_bootstrap, oltp_dsn, s3_settings
from smt_trace.common.result import ResultObject
from smt_trace.common.s3 import s3_client
from smt_trace.common.uow import UnitOfWork
from smt_trace.sink.__main__ import GROUP_ID
from smt_trace.sink.files import SOURCES, TELEMETRY_TOPIC, business_time

KEY_RE = re.compile(
    r"^(?P<source>[a-z_]+)/dt=(?P<dt>\d{4}-\d{2}-\d{2})/hour=(?P<hour>\d{2})/"
    r"(?P<topic>.+)-(?P<partition>\d+)-(?P<first>\d+)-(?P<last>\d+)\.parquet$"
)


def kafka_positions(wait_s: float) -> tuple[dict, dict]:
    """(low, high) watermarks and committed offsets per partition, once the sink caught up."""
    consumer = Consumer({"bootstrap.servers": kafka_bootstrap(), "group.id": GROUP_ID})
    try:
        metadata = consumer.list_topics(timeout=10).topics
        missing = [t for t in SOURCES if t not in metadata]
        if missing:
            raise RuntimeError(f"topics missing: {missing}")
        partitions = [TopicPartition(t, p) for t in SOURCES for p in metadata[t].partitions]
        deadline = time.monotonic() + wait_s
        while True:
            marks = {
                (tp.topic, tp.partition): consumer.get_watermark_offsets(tp, timeout=10)
                for tp in partitions
            }
            committed = {
                (tp.topic, tp.partition): tp.offset
                for tp in consumer.committed(partitions, timeout=10)
            }
            behind = {
                tp: (committed[tp], high)
                for tp, (low, high) in marks.items()
                if high > low and committed[tp] != high
            }
            if not behind:
                return marks, committed
            if time.monotonic() > deadline:
                raise RuntimeError(f"sink has not caught up (committed, high): {behind}")
            time.sleep(3)
    finally:
        consumer.close()


def read_lake(s3, bucket: str) -> list[tuple[str, pa.Table]]:
    files = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket):
        for item in page.get("Contents", []):
            key = item["Key"]
            if key.startswith("_check/"):
                continue
            body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
            files.append((key, pq.read_table(pa.BufferReader(body))))
    return files


def check_lake(wait_s: float) -> ResultObject:
    steps: list[str] = []
    try:
        marks, _committed = kafka_positions(wait_s)
        steps.append(f"sink caught up on {len(marks)} partitions")

        settings = s3_settings()
        files = read_lake(s3_client(settings), settings.bucket)
        offsets: dict[tuple, list[int]] = defaultdict(list)
        file_count: dict[str, int] = defaultdict(int)
        events: dict[str, list[tuple[str, dict]]] = defaultdict(list)
        for key, table in files:
            match = KEY_RE.match(key)
            if not match:
                raise RuntimeError(f"unexpected object key {key}")
            topic, partition = match["topic"], int(match["partition"])
            if SOURCES[topic].name != match["source"]:
                raise RuntimeError(f"{key}: topic does not match the source prefix")
            file_offsets = table.column("kafka_offset").to_pylist()
            if (min(file_offsets), max(file_offsets)) != (int(match["first"]), int(match["last"])):
                raise RuntimeError(f"{key}: offsets differ from the file name")
            offsets[(topic, partition)].extend(file_offsets)
            file_count[match["source"]] += 1
            if topic != TELEMETRY_TOPIC:
                for value in table.column("value").to_pylist():
                    at = business_time(topic, value)
                    if (f"{at:%Y-%m-%d}", f"{at:%H}") != (match["dt"], match["hour"]):
                        raise RuntimeError(f"{key}: a row's business hour is {at}")
                    events[topic].append((key, json.loads(value)))

        rows_per_source: dict[str, int] = defaultdict(int)
        duplicates = 0
        for tp, (low, high) in marks.items():
            got = offsets.get(tp, [])
            missing = set(range(low, high)) - set(got)
            if missing:
                raise RuntimeError(f"{tp}: {len(missing)} offsets missing from the lake")
            duplicates += len(got) - len(set(got))
            rows_per_source[SOURCES[tp[0]].name] += len(got)
        steps.append(f"every Kafka offset is in the lake ({duplicates} duplicate rows)")

        with UnitOfWork(oltp_dsn()) as uow:
            for topic, topic_events in events.items():
                table_name = SOURCES[topic].name
                ids = {(e["after"] or e["before"])["id"] for _, e in topic_events}
                oltp_rows = uow.conn.execute(
                    sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table_name))
                ).fetchone()[0]
                if len(ids) != oltp_rows:
                    raise RuntimeError(f"{table_name}: {len(ids)} ids in lake, {oltp_rows} in OLTP")
        steps.append(f"CDC ids match OLTP row counts for {len(events)} tables")

        history = defaultdict(list)
        for key, e in events["smt.public.recipe"]:
            row = e["after"] or e["before"]
            history[row["line_code"]].append((e["source"]["lsn"], e["op"], row, key))
        for line_code, changes in sorted(history.items()):
            changes.sort(key=lambda c: c[0])
            for _lsn, op, row, key in changes:
                partition = key.split("/")[1:3]
                steps.append(
                    f"  {line_code} op={op} v{row['recipe_version']} "
                    f"peak={row['peak_setpoint_c']:g} -> {'/'.join(partition)}"
                )
        smt03 = [(c[2]["recipe_version"], c[2]["peak_setpoint_c"]) for c in history["SMT-03"]]
        smt02 = [c[2]["recipe_version"] for c in history["SMT-02"]]
        if [v for v, _ in smt03] != [1, 2, 3] or not smt03[1][1] > smt03[0][1] == smt03[2][1]:
            raise RuntimeError(f"SMT-03 recipe history is {smt03}")
        if smt02 != [1]:
            raise RuntimeError(f"SMT-02 recipe history is {smt02}")
        steps.append("SMT-03 recipe v1 -> v2 -> v3 (raised, then reverted); SMT-02 v1 only")

        for source in sorted(rows_per_source):
            steps.append(f"  {source}: {file_count[source]} files, {rows_per_source[source]} rows")
        return ResultObject(True, data=steps, message="lake check passed")
    except Exception as exc:
        return ResultObject(False, data=steps, message="lake check failed", error=repr(exc))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--wait", type=float, default=180, help="seconds to wait for the sink")
    result = check_lake(parser.parse_args().wait)
    for step in result.data:
        print(f"  ok: {step}")
    print(result.message)
    if result.error:
        print(result.error)
    sys.exit(0 if result.success else 1)
