from smt_trace.cdc import cdc_topics, connector_config
from smt_trace.simulator.repository import TABLES
from smt_trace.sink.files import SOURCES


def config() -> dict:
    return connector_config("postgres-oltp", "5432", "oltp", "secret", "oltp")


def test_captures_all_five_tables():
    included = config()["table.include.list"].split(",")
    assert sorted(included) == sorted(f"public.{t}" for t in TABLES)
    assert len(included) == 5


def test_settings_the_pipeline_relies_on():
    c = config()
    assert c["plugin.name"] == "pgoutput"
    assert c["decimal.handling.mode"] == "double"
    assert c["topic.prefix"] == "smt"
    assert c["tombstones.on.delete"] == "false"
    assert c["slot.name"] == "smt_oltp"
    assert c["publication.name"] == "smt_oltp"
    assert c["publication.autocreate.mode"] == "filtered"


def test_sink_reads_every_cdc_topic():
    assert set(cdc_topics()) <= set(SOURCES)
