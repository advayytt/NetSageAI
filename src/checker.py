import re
import ipaddress

# deterministic rule checker for netsage ai
# every rule looks at the raw show output text plus the topology note and
# returns a finding dict if it matches. nothing here calls an llm.
# each finding carries the evidence line it matched on so the reviewer can
# see why the rule fired instead of trusting the label.


def _finding(rule_id, fault, layer, evidence, next_command, fix_steps, confidence):
    return {
        "rule_id": rule_id,
        "root_cause": fault,
        "osi_layer": layer,
        "evidence": evidence,
        "next_command": next_command,
        "fix_steps": fix_steps,
        "confidence": confidence,
    }


def _lines(text):
    # show outputs in cases.csv are semicolon separated on one line,
    # real captures are newline separated. handle both.
    parts = re.split(r"[;\n]", text or "")
    return [p.strip() for p in parts if p.strip()]


def _find_line(text, pattern):
    for ln in _lines(text):
        if re.search(pattern, ln, re.IGNORECASE):
            return ln
    return None


# ---------------- layer 1 / 2 rules ----------------


def check_interface_down(text):
    ln = _find_line(text, r"administratively down")
    if not ln:
        return None
    m = re.search(r"([A-Za-z]+Ethernet[\d/.]+|Serial[\d/.]+|Vlan\d+)", ln)
    intf = m.group(1) if m else "the interface"
    return _finding(
        "IF_ADMIN_DOWN",
        "Interface %s is administratively down" % intf,
        "Layer 2",
        ln,
        "show ip interface brief",
        ["configure terminal", "interface %s" % intf, "no shutdown", "end"],
        0.95,
    )


def check_shutdown_in_config(text):
    # a bare shutdown line inside an interface block
    for ln in _lines(text):
        if re.fullmatch(r"shutdown", ln, re.IGNORECASE):
            intf = None
            for prev in _lines(text):
                m = re.match(r"interface\s+([A-Za-z][\w/.:-]*)", prev, re.IGNORECASE)
                if m:
                    intf = m.group(1)
            if intf:
                return _finding(
                    "IF_SHUTDOWN_CFG",
                    "Interface %s left in shutdown state in running config" % intf,
                    "Layer 2",
                    "interface %s ... shutdown" % intf,
                    "show running-config interface %s" % intf,
                    ["configure terminal", "interface %s" % intf, "no shutdown", "end"],
                    0.92,
                )
    return None


def check_trunk_vlan_pruned(text, note=""):
    ln = _find_line(text, r"trunk allowed vlan")
    if not ln:
        return None
    allowed = re.findall(r"\d+", ln.split("vlan", 1)[-1])
    wanted = re.findall(r"VLAN\s*(\d+)", note, re.IGNORECASE)
    missing = [v for v in wanted if v not in allowed]
    if not missing:
        # the case text often names the missing vlan directly
        m = re.search(r"VLAN\s*(\d+)\s*missing", ln, re.IGNORECASE)
        if m:
            missing = [m.group(1)]
    if not missing:
        return None
    v = missing[0]
    return _finding(
        "TRUNK_VLAN_PRUNED",
        "VLAN %s is not in the trunk allowed list" % v,
        "Layer 2",
        ln,
        "show interfaces trunk",
        [
            "configure terminal",
            "interface <trunk-port>",
            "switchport trunk allowed vlan add %s" % v,
            "end",
        ],
        0.9,
    )


def check_access_instead_of_trunk(text, note=""):
    hits = [ln for ln in _lines(text) if re.search(r"switchport mode access", ln, re.IGNORECASE)]
    if len(hits) < 2:
        return None
    # two switch-facing ports both in access mode means the uplink never trunks
    return _finding(
        "UPLINK_NOT_TRUNK",
        "Inter-switch link is configured as an access port instead of a trunk",
        "Layer 2",
        "; ".join(hits),
        "show interfaces trunk",
        [
            "configure terminal",
            "interface <uplink-port>",
            "switchport trunk encapsulation dot1q",
            "switchport mode trunk",
            "end",
        ],
        0.88,
    )


def check_native_vlan_mismatch(text):
    vals = re.findall(r"native vlan\s+(\d+)", text or "", re.IGNORECASE)
    if len(vals) >= 2 and len(set(vals)) > 1:
        return _finding(
            "NATIVE_VLAN_MISMATCH",
            "Native VLAN mismatch across the trunk (%s vs %s)" % (vals[0], vals[1]),
            "Layer 2",
            _find_line(text, r"native vlan"),
            "show interfaces trunk",
            [
                "configure terminal",
                "interface <trunk-port>",
                "switchport trunk native vlan %s" % vals[0],
                "end",
            ],
            0.9,
        )
    return None


def check_wrong_access_vlan(text, note=""):
    m = re.search(r"switchport access vlan\s+(\d+)", text or "", re.IGNORECASE)
    if not m:
        return None
    configured = m.group(1)
    wanted = re.findall(r"VLAN\s*(\d+)", note, re.IGNORECASE)
    if wanted and configured not in wanted:
        return _finding(
            "WRONG_ACCESS_VLAN",
            "Port is in VLAN %s but the host belongs to VLAN %s" % (configured, wanted[0]),
            "Layer 2",
            _find_line(text, r"switchport access vlan"),
            "show vlan brief",
            [
                "configure terminal",
                "interface <access-port>",
                "switchport access vlan %s" % wanted[0],
                "end",
            ],
            0.9,
        )
    return None


def check_vtp_domain(text):
    doms = re.findall(r"vtp domain\s+([A-Za-z0-9._-]+)", text or "", re.IGNORECASE)
    if len(doms) >= 2 and doms[0] != doms[1] and doms[0].lower() == doms[1].lower():
        return _finding(
            "VTP_DOMAIN_CASE",
            "VTP domain names differ by case (%s vs %s), VTP treats them as different domains"
            % (doms[0], doms[1]),
            "Layer 2",
            _find_line(text, r"vtp domain"),
            "show vtp status",
            ["configure terminal", "vtp domain %s" % doms[0], "end"],
            0.88,
        )
    if len(doms) >= 2 and doms[0] != doms[1]:
        return _finding(
            "VTP_DOMAIN_MISMATCH",
            "VTP domain mismatch between switches (%s vs %s)" % (doms[0], doms[1]),
            "Layer 2",
            _find_line(text, r"vtp domain"),
            "show vtp status",
            ["configure terminal", "vtp domain %s" % doms[0], "end"],
            0.88,
        )
    return None


def check_dai_trust(text):
    if re.search(r"arp inspection trust\s+missing", text or "", re.IGNORECASE):
        return _finding(
            "DAI_UNTRUSTED_UPLINK",
            "Uplink port is not a DAI trusted port, so valid ARP replies get dropped",
            "Layer 2",
            _find_line(text, r"arp inspection"),
            "show ip arp inspection interfaces",
            [
                "configure terminal",
                "interface <uplink-port>",
                "ip arp inspection trust",
                "end",
            ],
            0.85,
        )
    return None


def check_port_security(text):
    ln = _find_line(text, r"PSECURE_VIOLATION|err-?disabled")
    if not ln:
        return None
    m = re.search(r"port\s+(\S+)", ln, re.IGNORECASE)
    intf = m.group(1) if m else "<port>"
    return _finding(
        "PORT_SECURITY_VIOLATION",
        "Port security violation put %s into err-disabled state" % intf,
        "Layer 2",
        ln,
        "show port-security interface %s" % intf,
        [
            "configure terminal",
            "interface %s" % intf,
            "shutdown",
            "no shutdown",
            "switchport port-security maximum 2",
            "end",
        ],
        0.9,
    )


def check_cdp_disabled(text):
    if re.search(r"no cdp run", text or "", re.IGNORECASE):
        return _finding(
            "CDP_DISABLED",
            "CDP is disabled globally so no neighbours are learned",
            "Layer 2",
            _find_line(text, r"no cdp run"),
            "show cdp neighbors",
            ["configure terminal", "cdp run", "end"],
            0.95,
        )
    return None


def check_missing_dot1q(text):
    if re.search(r"missing encapsulation dot1q", text or "", re.IGNORECASE):
        m = re.search(r"interface\s+([A-Za-z][\w/.:-]*\.(\d+))", text, re.IGNORECASE)
        intf = m.group(1) if m else "<sub-interface>"
        vlan = m.group(2) if m else "<vlan>"
        return _finding(
            "NO_DOT1Q_ENCAP",
            "Sub-interface %s has no 802.1Q encapsulation, so tagged frames are never matched" % intf,
            "Layer 2",
            _find_line(text, r"missing encapsulation"),
            "show running-config interface %s" % intf,
            [
                "configure terminal",
                "interface %s" % intf,
                "encapsulation dot1Q %s" % vlan,
                "end",
            ],
            0.92,
        )
    return None


# ---------------- layer 3 rules ----------------


def check_gateway_outside_subnet(text, note=""):
    blob = (text or "") + " " + (note or "")
    host = re.search(r"IP\s+(\d+\.\d+\.\d+\.\d+)[^\d]+mask\s+(\d+\.\d+\.\d+\.\d+)", blob, re.IGNORECASE)
    gw = re.search(r"Gateway\s+(\d+\.\d+\.\d+\.\d+)", blob, re.IGNORECASE)
    if not host or not gw:
        return None
    try:
        net = ipaddress.ip_network("%s/%s" % (host.group(1), host.group(2)), strict=False)
        gaddr = ipaddress.ip_address(gw.group(1))
    except ValueError:
        return None
    if gaddr not in net:
        return _finding(
            "GW_OUTSIDE_SUBNET",
            "Default gateway %s is outside the host subnet %s" % (gaddr, net),
            "Layer 3",
            "host %s/%s, gateway %s" % (host.group(1), host.group(2), gaddr),
            "show ip interface brief",
            [
                "Correct the host default gateway to an address inside %s" % net,
                "or move the router SVI into the host subnet",
            ],
            0.93,
        )
    return None


def check_gateway_mismatch(text, note=""):
    blob = (text or "") + " " + (note or "")
    cfg = re.search(r"Default Gateway\s+(\d+\.\d+\.\d+\.\d+)", blob, re.IGNORECASE)
    real = re.search(r"Gateway set to (\d+\.\d+\.\d+\.\d+)|Gateway on .*?(\d+\.\d+\.\d+\.\d+)", blob, re.IGNORECASE)
    gws = re.findall(r"[Gg]ateway[^\d]{0,20}(\d+\.\d+\.\d+\.\d+)", blob)
    if len(set(gws)) == 1 and cfg:
        # only one gateway value present, compare against the .1 convention
        host_ip = re.search(r"IP\s+(\d+\.\d+\.\d+\.\d+)/(\d+)", blob)
        if host_ip:
            try:
                net = ipaddress.ip_network("%s/%s" % (host_ip.group(1), host_ip.group(2)), strict=False)
                if ipaddress.ip_address(cfg.group(1)) not in net:
                    return None  # handled by the subnet rule
                expected = str(list(net.hosts())[0])
                if cfg.group(1) != expected:
                    return _finding(
                        "GW_MISMATCH",
                        "Host default gateway %s does not match the router address %s on this segment"
                        % (cfg.group(1), expected),
                        "Layer 3",
                        "Default Gateway %s configured on host" % cfg.group(1),
                        "show ip interface brief",
                        ["Set the host default gateway to %s" % expected],
                        0.8,
                    )
            except ValueError:
                return None
    if real and cfg:
        other = real.group(1) or real.group(2)
        if other and other != cfg.group(1):
            return _finding(
                "GW_MISMATCH",
                "Host gateway %s does not match the router interface %s" % (cfg.group(1), other),
                "Layer 3",
                "host says %s, router is %s" % (cfg.group(1), other),
                "show ip interface brief",
                ["Set the host default gateway to %s" % other],
                0.9,
            )
    return None


def check_duplicate_ip(text):
    ln = _find_line(text, r"DUP_ADDR|Duplicate address")
    if not ln:
        return None
    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", ln)
    ip = m.group(1) if m else "<address>"
    return _finding(
        "DUPLICATE_IP",
        "Duplicate IP address %s detected on the segment" % ip,
        "Layer 3",
        ln,
        "show arp",
        [
            "Identify both hosts holding %s using show arp" % ip,
            "Re-address one host or move it to DHCP",
            "clear arp-cache",
        ],
        0.95,
    )


def check_bad_static_route(text):
    ln = _find_line(text, r"ip route")
    if not ln:
        return None
    if re.search(r"unreachable|invalid|not reachable", ln, re.IGNORECASE):
        m = re.search(r"ip route\s+(\S+)\s+(\S+)\s+(\d+\.\d+\.\d+\.\d+)", ln)
        nh = m.group(3) if m else "<next-hop>"
        return _finding(
            "STATIC_ROUTE_BAD_NH",
            "Static route points at next-hop %s which is not reachable" % nh,
            "Layer 3",
            ln,
            "show ip route %s" % nh,
            [
                "configure terminal",
                "no ip route <prefix> <mask> %s" % nh,
                "ip route <prefix> <mask> <valid-next-hop>",
                "end",
            ],
            0.9,
        )
    return None


def check_ospf_hello_mismatch(text):
    vals = re.findall(r"hello-interval\s+(\d+)", text or "", re.IGNORECASE)
    if len(vals) >= 2 and len(set(vals)) > 1:
        return _finding(
            "OSPF_HELLO_MISMATCH",
            "OSPF hello interval mismatch (%s vs %s) prevents adjacency" % (vals[0], vals[1]),
            "Layer 3",
            _find_line(text, r"hello-interval"),
            "show ip ospf interface",
            [
                "configure terminal",
                "interface <link>",
                "ip ospf hello-interval %s" % vals[0],
                "end",
            ],
            0.93,
        )
    return None


def check_ospf_passive(text):
    ln = _find_line(text, r"passive-interface")
    if not ln or re.search(r"passive-interface default", ln, re.IGNORECASE):
        return None
    m = re.search(r"passive-interface\s+(\S+)", ln, re.IGNORECASE)
    intf = m.group(1) if m else "<interface>"
    return _finding(
        "OSPF_PASSIVE_ON_LINK",
        "OSPF passive-interface is set on %s, so hellos are suppressed on an active link" % intf,
        "Layer 3",
        ln,
        "show ip ospf interface %s" % intf,
        [
            "configure terminal",
            "router ospf 1",
            "no passive-interface %s" % intf,
            "end",
        ],
        0.9,
    )


def check_redistribute_subnets(text):
    if re.search(r"missing subnets", text or "", re.IGNORECASE):
        m = re.search(r"redistribute\s+(\S+\s*\d*)", text, re.IGNORECASE)
        src = m.group(1).strip() if m else "<protocol>"
        return _finding(
            "REDIST_NO_SUBNETS",
            "OSPF redistribution is missing the subnets keyword, so only classful networks are injected",
            "Layer 3",
            _find_line(text, r"redistribute"),
            "show ip route ospf",
            [
                "configure terminal",
                "router ospf 1",
                "redistribute %s subnets" % src,
                "end",
            ],
            0.85,
        )
    return None


def check_nat_overload(text):
    if re.search(r"missing overload", text or "", re.IGNORECASE):
        m = re.search(r"interface\s+([A-Za-z][\w/.:-]*)", text, re.IGNORECASE)
        intf = m.group(1) if m else "<wan-interface>"
        return _finding(
            "NAT_NO_OVERLOAD",
            "NAT is configured without the overload keyword, so only one host can translate at a time",
            "Layer 3",
            _find_line(text, r"ip nat inside source"),
            "show ip nat translations",
            [
                "configure terminal",
                "no ip nat inside source list 1 interface %s" % intf,
                "ip nat inside source list 1 interface %s overload" % intf,
                "end",
            ],
            0.92,
        )
    return None


def check_nat_interface_direction(text):
    if re.search(r"missing ip nat inside", text or "", re.IGNORECASE):
        m = re.search(r"interface\s+([A-Za-z][\w/.:-]*)\s+missing ip nat inside", text, re.IGNORECASE)
        intf = m.group(1) if m else "<inside-interface>"
        return _finding(
            "NAT_NO_INSIDE",
            "Inside interface %s is not marked ip nat inside, so static NAT never triggers" % intf,
            "Layer 3",
            _find_line(text, r"ip nat inside"),
            "show ip nat statistics",
            [
                "configure terminal",
                "interface %s" % intf,
                "ip nat inside",
                "end",
            ],
            0.9,
        )
    return None


def check_hsrp_timers(text):
    hello = re.findall(r"hello\s+(\d+)", text or "", re.IGNORECASE)
    if len(hello) >= 2 and len(set(hello)) > 1:
        return _finding(
            "HSRP_TIMER_MISMATCH",
            "HSRP hello timers differ between peers (%s vs %s), causing repeated failover"
            % (hello[0], hello[1]),
            "Layer 3",
            _find_line(text, r"standby"),
            "show standby brief",
            [
                "configure terminal",
                "interface <hsrp-interface>",
                "standby 1 timers %s %s" % (hello[0], int(hello[0]) * 3),
                "end",
            ],
            0.87,
        )
    return None


def check_ipv6_ra_suppressed(text):
    if re.search(r"nd suppress-ra", text or "", re.IGNORECASE):
        m = re.search(r"interface\s+([A-Za-z][\w/.:-]*)", text, re.IGNORECASE)
        intf = m.group(1) if m else "<interface>"
        return _finding(
            "IPV6_RA_SUPPRESSED",
            "Router advertisements are suppressed on %s so SLAAC clients get no prefix" % intf,
            "Layer 3",
            _find_line(text, r"suppress-ra"),
            "show ipv6 interface %s" % intf,
            [
                "configure terminal",
                "interface %s" % intf,
                "no ipv6 nd suppress-ra",
                "end",
            ],
            0.9,
        )
    return None


# ---------------- layer 4 rules ----------------

WELL_KNOWN = {
    "20": "FTP data",
    "21": "FTP control",
    "22": "SSH",
    "23": "Telnet",
    "25": "SMTP",
    "53": "DNS",
    "80": "HTTP",
    "443": "HTTPS",
}


def check_acl_deny(text):
    ln = _find_line(text, r"access-list.*\bdeny\b")
    if not ln:
        return None
    m = re.search(r"eq\s+(\w+)", ln, re.IGNORECASE)
    port = m.group(1) if m else "the destination port"
    svc = WELL_KNOWN.get(port, port)
    return _finding(
        "ACL_EXPLICIT_DENY",
        "An extended ACL explicitly denies %s traffic from this source" % svc,
        "Layer 4",
        ln,
        "show access-lists",
        [
            "configure terminal",
            "ip access-list extended 101",
            "no deny tcp <source> <wildcard> host <dest> eq %s" % port,
            "permit tcp <source> <wildcard> host <dest> eq %s" % port,
            "end",
        ],
        0.92,
    )


def check_acl_missing_port(text):
    m = re.search(r"missing port (\d+)", text or "", re.IGNORECASE)
    if not m:
        return None
    port = m.group(1)
    svc = WELL_KNOWN.get(port, "port " + port)
    return _finding(
        "ACL_MISSING_PORT",
        "ACL permits some traffic but has no entry for %s (port %s)" % (svc, port),
        "Layer 4",
        _find_line(text, r"access-list"),
        "show access-lists",
        [
            "configure terminal",
            "ip access-list extended <name-or-number>",
            "permit tcp <source> <wildcard> host <dest> eq %s" % port,
            "end",
        ],
        0.88,
    )


# ---------------- layer 7 rules ----------------


def check_dhcp_pool_exhausted(text):
    ln = _find_line(text, r"zero available|0 available|leased")
    if not ln:
        return None
    tot = re.search(r"total addresses\s+(\d+)", text or "", re.IGNORECASE)
    lea = re.search(r"leased\s+(\d+)", text or "", re.IGNORECASE)
    if tot and lea and int(tot.group(1)) == int(lea.group(1)):
        return _finding(
            "DHCP_POOL_EXHAUSTED",
            "DHCP pool is fully leased (%s of %s), new clients fall back to APIPA"
            % (lea.group(1), tot.group(1)),
            "Layer 7",
            ln,
            "show ip dhcp pool",
            [
                "configure terminal",
                "ip dhcp pool LAN_POOL",
                "network <wider-subnet> <mask>",
                "end",
                "clear ip dhcp binding *",
            ],
            0.9,
        )
    return None


def check_dhcp_helper(text):
    if re.search(r"missing ip helper-address", text or "", re.IGNORECASE):
        m = re.search(r"interface\s+([A-Za-z][\w/.:-]*)", text, re.IGNORECASE)
        intf = m.group(1) if m else "<client-facing-interface>"
        return _finding(
            "DHCP_NO_HELPER",
            "No ip helper-address on %s, so DHCP Discover broadcasts are never relayed" % intf,
            "Layer 7",
            _find_line(text, r"helper-address"),
            "show running-config interface %s" % intf,
            [
                "configure terminal",
                "interface %s" % intf,
                "ip helper-address <dhcp-server-ip>",
                "end",
            ],
            0.9,
        )
    return None


def check_dns_lookup_disabled(text):
    if re.search(r"no ip domain-lookup", text or "", re.IGNORECASE):
        m = re.search(r"ip name-server\s+(\d+\.\d+\.\d+\.\d+)", text, re.IGNORECASE)
        srv = m.group(1) if m else "<dns-server>"
        return _finding(
            "DNS_LOOKUP_DISABLED",
            "Name resolution is disabled on the gateway, so hostnames never resolve",
            "Layer 7",
            _find_line(text, r"domain-lookup"),
            "show hosts",
            [
                "configure terminal",
                "ip domain-lookup",
                "ip name-server %s" % srv,
                "end",
            ],
            0.88,
        )
    return None


def check_radius_secret(text):
    ln = _find_line(text, r"radius-server host")
    if ln and re.search(r"incorrect|wrong|mismatch", ln, re.IGNORECASE):
        return _finding(
            "RADIUS_SECRET_MISMATCH",
            "RADIUS shared secret on the authenticator does not match the server",
            "Layer 7",
            ln,
            "debug radius authentication",
            [
                "configure terminal",
                "radius-server host <server-ip> key <correct-shared-secret>",
                "end",
            ],
            0.85,
        )
    return None


# rules that take only the show output
SINGLE_ARG_RULES = [
    check_interface_down,
    check_shutdown_in_config,
    check_native_vlan_mismatch,
    check_vtp_domain,
    check_dai_trust,
    check_port_security,
    check_cdp_disabled,
    check_missing_dot1q,
    check_duplicate_ip,
    check_bad_static_route,
    check_ospf_hello_mismatch,
    check_ospf_passive,
    check_redistribute_subnets,
    check_nat_overload,
    check_nat_interface_direction,
    check_hsrp_timers,
    check_ipv6_ra_suppressed,
    check_acl_deny,
    check_acl_missing_port,
    check_dhcp_pool_exhausted,
    check_dhcp_helper,
    check_dns_lookup_disabled,
    check_radius_secret,
]

# rules that also need the topology note for context
TWO_ARG_RULES = [
    check_trunk_vlan_pruned,
    check_access_instead_of_trunk,
    check_wrong_access_vlan,
    check_gateway_outside_subnet,
    check_gateway_mismatch,
]


def run_checks(show_outputs, topology_note=""):
    findings = []
    for rule in SINGLE_ARG_RULES:
        try:
            r = rule(show_outputs)
        except Exception as e:
            r = None
            print("rule %s failed: %s" % (rule.__name__, e))
        if r:
            findings.append(r)
    for rule in TWO_ARG_RULES:
        try:
            r = rule(show_outputs, topology_note)
        except Exception as e:
            r = None
            print("rule %s failed: %s" % (rule.__name__, e))
        if r:
            findings.append(r)

    findings.sort(key=lambda f: f["confidence"], reverse=True)
    status = "ERRORS_DETECTED" if findings else "NO_RULE_MATCH"
    return {"status": status, "findings": findings, "rule_count": len(findings)}


if __name__ == "__main__":
    import csv
    import sys
    import pathlib

    path = pathlib.Path(__file__).resolve().parents[1] / "data" / "cases.csv"
    hits = 0
    total = 0
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            total += 1
            res = run_checks(row["show_outputs"], row["topology_note"])
            top = res["findings"][0]["rule_id"] if res["findings"] else "-"
            if res["findings"]:
                hits += 1
            print("%-8s %-18s %-22s %s" % (row["case_id"], res["status"], top, row["expected_fault"]))
    print("\n%d of %d cases matched at least one rule" % (hits, total))
    if hits < total:
        sys.stderr.write("cases with no rule match fall through to the llm\n")
