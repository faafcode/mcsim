"""Builds the YAMCS database (Mission Database, XTCE XML) of mc-sim from flyby/tmtc.py.

Usage from the project folder:  python yamcs/mdb_build.py
Result:                         yamcs/src/main/yamcs/mdb/flyby.xml
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from yamcs.pymdb import (  # noqa: E402
    AbsoluteTimeArgument, Epoch, IntegerTimeEncoding, AlarmLevel, AlgorithmCheck, ArgumentEntry, Command, CommandLevel, CompleteVerifier, Container, DataSource,
    EnumeratedArgument, EnumeratedParameter, EnumerationAlarm, FloatParameter, InputParameter,
    IntegerArgument, IntegerEncoding, IntegerEncodingScheme, IntegerParameter, ParameterEntry,
    StringEncoding, StringParameter, System, TerminationAction, ThresholdAlarm, TransmissionConstraint, UnnamedAlgorithm, any_of, ccsds, eq,
    float32_t, gt, ne, uint8_t, uint16_t, uint32_t,
)

from flyby import tmtc  # noqa: E402

INT_ENC = {"B": uint8_t, "H": uint16_t, "I": uint32_t}
uint64_t = IntegerEncoding(bits=64, scheme=IntegerEncodingScheme.UNSIGNED)


def parameter(system, f: tmtc.F):
    common = dict(system=system, name=f.name, short_description=f.desc or None, units=f.units)
    if f.enum:
        alarm = None
        if f.enum_alarm:
            alarm = EnumerationAlarm({v: AlarmLevel[lvl] for v, lvl in f.enum_alarm})
        return EnumeratedParameter(choices=list(enumerate(f.enum)), encoding=INT_ENC[f.fmt], alarm=alarm, **common)
    if f.fmt.endswith("s"):         # fixed-length text; Yamcs cuts at the first null byte
        return StringParameter(encoding=StringEncoding(bits=8 * int(f.fmt[:-1])), **common)
    if f.fmt == "f":
        alarm = None
        if f.warn_low is not None or f.crit_low is not None:
            alarm = ThresholdAlarm(warning_low=f.warn_low, critical_low=f.crit_low)
        return FloatParameter(encoding=float32_t, alarm=alarm, **common)
    return IntegerParameter(signed=False, bits=8 * {"B": 1, "H": 2, "I": 4}[f.fmt], encoding=INT_ENC[f.fmt], **common)


def argument(a: tmtc.Arg):
    if a.time:                      # point in time: Yamcs shows a date picker, Unix seconds (uint32) in the packet
        return AbsoluteTimeArgument(a.name, reference=Epoch.UNIX, encoding=IntegerTimeEncoding(bits=32),
                                    short_description=a.desc or None)
    if a.enum:
        return EnumeratedArgument(a.name, choices=list(enumerate(a.enum)), encoding=INT_ENC[a.fmt],
                                  short_description=a.desc or None)
    return IntegerArgument(a.name, signed=False, bits=8 * {"B": 1, "H": 2, "I": 4}[a.fmt],
                           minimum=a.minimum, maximum=a.maximum, units=a.units,
                           encoding=INT_ENC[a.fmt], short_description=a.desc or None)


def ground_rules(p: dict) -> dict:
    """Locks on the ground per command (in addition to gs_link == LINK from the base command). Yamcs sends the
    command only if the last telemetry meets the condition, otherwise it fails at once
    ("Transmission constraint"). The panel shows the same rules as the lock reason (web/mcc.js, #why).
    The check on board (flyby/sat_sim.py) stays: telemetry can be stale, commands also come from scripts."""
    r, bs = p["prop_ready_reason"], p["burn_state"]
    return {
        # Fire now only if the satellite itself reports "ready to fire" (profile, mode, tank, battery, preparation)
        "THRUSTER_FIRE": eq(p["prop_ready"], "READY"),
        # Time tag: the satellite checks battery and preparation only at ignition, the rest must fit now
        "BURN_SCHEDULE": any_of(eq(r, "NONE"), eq(r, "LOW_POWER"), eq(r, "PREP_COLD")),
        "BURN_CANCEL": any_of(eq(bs, "ARMED"), eq(bs, "SLEW"), eq(bs, "FIRING")),
        # Only propulsion with preparation (catalyst bed, cathode, valves) has a minimum temperature
        "PROP_PREPARE": gt(p["prep_min"], 0),
        "DEPLOY_PANELS": ne(p["panel_state"], "DEPLOYED"),
        "STOW_PANELS": ne(p["panel_state"], "STOWED"),
    }


# Which acknowledgement belongs to which command: the satellite returns the CCSDS sequence counter of the command
# (ack_tc_seq), Yamcs notes the counter it sent in the command history (ccsds-seqcount, set by IssCommandPostprocessor).
# null = no result yet, keep waiting: nothing sent yet, or the acknowledgement of another command (the algorithm also
# starts with the last known values, i.e. an old acknowledgement).
# "java-expression" is compiled by Yamcs itself (Janino) and needs no JavaScript engine: spares memory on the Pi.
ACK_CHECK = """
if (tc_seq == null || ack_seq == null || result == null) return null;
if (tc_seq.getEngValue().toLong() != ack_seq.getEngValue().toLong()) return null;
String r = result.getEngValue().toString();
if ("EXECUTED".equals(r)) return Boolean.TRUE;
if (!"REJECTED".equals(r)) return null;
Object why = reason == null ? null : reason.getEngValue();
return new org.yamcs.commanding.VerificationResult(false, "rejected on board: " + why, why);
"""


def ack_check(p: dict) -> AlgorithmCheck:
    return AlgorithmCheck(UnnamedAlgorithm("java-expression", ACK_CHECK, inputs=[
        InputParameter("/yamcs/cmdHist/ccsds-seqcount", name="tc_seq"),
        InputParameter(p["ack_tc_seq"], name="ack_seq"),
        InputParameter(p["ack_result"], name="result"),
        InputParameter(p["ack_reason"], name="reason"),
    ]))


def build() -> System:
    system = System("flyby")
    hdr = ccsds.add_ccsds_header(system)

    # --- Telemetry ----------------------------------------------------------
    pkt_time = IntegerParameter(system, "pkt_time", signed=False, bits=64, encoding=uint64_t, units="ms",
                                short_description="Time stamp of the packet (ms since 1970, simulation time)")
    pkt_count = IntegerParameter(system, "pkt_count", signed=False, bits=32, encoding=uint32_t,
                                 short_description="Packet counter")
    base = Container(system, "flyby_packet", abstract=True, base=hdr.tm_container,
                     entries=[ParameterEntry(pkt_time), ParameterEntry(pkt_count)],
                     short_description="Common secondary header: time + packet counter")

    params = {}
    for apid, (name, fields) in tmtc.PACKETS.items():
        ps = [parameter(system, f) for f in fields]
        params.update({p.name: p for p in ps})
        Container(system, name, base=base, condition=eq(hdr.tm_apid, apid),
                  entries=[ParameterEntry(p) for p in ps])

    # Ground parameters without a packet: flyby.server sets them through the Yamcs API (for the displays)
    for name, desc in tmtc.GROUND:
        StringParameter(system, name, short_description=desc, data_source=DataSource.LOCAL)

    # --- Telecommands -------------------------------------------------------
    opcode = IntegerArgument("opcode", signed=False, bits=8, encoding=uint8_t)
    tc_base = Command(
        system, "flyby_tc", abstract=True, base=hdr.tc_command,
        assignments={hdr.tc_secondary_header.name: False, hdr.tc_apid.name: tmtc.APID_TC},
        arguments=[opcode], entries=[ArgumentEntry(opcode)],
        # Send only if the ground station reports a radio link (= during a pass)
        constraint=TransmissionConstraint(eq(params["gs_link"], "LINK")),
    )
    rules = ground_rules(params)
    for c in tmtc.TCS:
        args = [argument(a) for a in c.args]
        rule = rules.get(c.name)
        cmd = Command(system, c.name, base=tc_base, short_description=c.desc,
                      assignments={"opcode": c.opcode}, arguments=args,
                      entries=[ArgumentEntry(a) for a in args], level=CommandLevel[c.level],
                      warning_message=c.warning,
                      constraint=[TransmissionConstraint(rule)] if rule is not None else None)
        # Only the command's own acknowledgement counts; without it within 5 s the command counts as failed
        cmd.complete_verifiers.append(CompleteVerifier(check=ack_check(params), timeout=5,
                                                       on_success=TerminationAction.SUCCESS,
                                                       on_fail=TerminationAction.FAIL,
                                                       on_timeout=TerminationAction.FAIL))
    return system


if __name__ == "__main__":
    out = ROOT / "yamcs/src/main/yamcs/mdb/flyby.xml"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as fp:
        build().dump(fp)
    print(f"written: {out.relative_to(ROOT)}")
