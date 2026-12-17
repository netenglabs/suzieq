## MikroTik RouterOS support - beta feature

SuzieQ polls MikroTik devices running **RouterOS v7** through the RouterOS REST API
(`/rest/<menu>`), which returns JSON for every menu. RouterOS v6 has no REST API and is not
supported. Tested with RouterOS 7.15.2 (CRS328-24P-4S+) and 7.20 (RB3011UiAS).

The running configuration (`devconfig`) is the one exception: the REST API cannot return
`/export`, so SuzieQ runs `/export terse` over SSH (port 22) with the same credentials.

Ethernet link rate and SFP module data are only reported by the read-only `monitor` action. SuzieQ
lists the enabled entries (`GET interface/ethernet`) and then runs the monitor once on all of them
(`POST interface/ethernet/monitor` with `once`). This needs no write permission. It takes about
0.1 s on a 28-port CRS328.

### Device preparation

1. Enable the REST API. HTTPS (`www-ssl`) is recommended; plain HTTP (`www`) also works.

    ```
    /certificate add name=suzieq-https common-name=<device-address> days-valid=3650
    /certificate sign suzieq-https
    /ip service set www-ssl certificate=suzieq-https disabled=no
    ```

    SuzieQ does not verify the device certificate (RouterOS ships self-signed certificates).

2. Create a dedicated, least-privilege group and user. Do **not** reuse the built-in `read` group:
   it includes the `sensitive` policy, which makes `/export` and several REST menus return
   private keys, pre-shared keys and passwords.

    ```
    /user group add name=suzieq policy=ssh,read,api,rest-api,!local,!telnet,!ftp,!reboot,!write,!policy,!test,!winbox,!password,!web,!sniff,!sensitive,!romon
    /user add name=suzieq group=suzieq password=<password> address=<poller-address>/32
    ```

    `ssh` is only needed for `devconfig`. SuzieQ also redacts secret-bearing values
    (`password=`, `private-key=`, `preshared-key=`, ...) from the configuration before storing it,
    but that is a safety net, not a substitute for removing `sensitive`.

### Inventory

SuzieQ cannot auto-detect RouterOS, so the device type must be given as `devtype: routeros`, and
the transport must be `https` or `http`.

```yaml
sources:
- name: mikrotik
  hosts:
  - url: https://10.0.0.1
  - url: https://10.0.0.2
  - url: http://10.0.0.3          # www service, no TLS

devices:
- name: routeros
  devtype: routeros
  transport: https
  ignore-known-hosts: true      # devconfig uses SSH; omit if host keys are in known_hosts

auths:
- name: suzieq-ro
  username: suzieq
  password: env:SUZIEQ_ROUTEROS_PASSWORD

namespaces:
- name: site1
  source: mikrotik
  device: routeros
  auth: suzieq-ro
```

The Ansible source maps `ansible_network_os` values `routeros` and
`community.routeros.routeros` to `devtype: routeros` automatically, using `https` on port 443
(`ansible_port: 80` selects `http`; `ansible_port: 22` is ignored because Ansible uses it for SSH).

### Supported tables

| Table | RouterOS source |
|---|---|
| device | `system/resource`, `system/routerboard` (absent on CHR), `system/identity` |
| interfaces | `interface`, `ip/address`, `ipv6/address`, `interface/vlan`, `interface/bridge/port`, `interface/bonding`, `ip/vrf`, `system/clock`, `interface/ethernet/monitor` |
| routes | `ip/route`, `ipv6/route` |
| lldp | `ip/neighbor` (LLDP, CDP and MNDP discoveries) |
| arpnd | `ip/arp`, `ipv6/neighbor` |
| macs | `interface/bridge/host` |
| vlan | `interface/bridge`, `interface/bridge/vlan`, `interface/vlan` |
| bgp | `routing/bgp/connection`, `routing/bgp/session`, `routing/bgp/template`, `routing/bgp/instance` (7.20+), `routing/id` |
| ospfIf | `routing/ospf/interface`, `routing/ospf/instance`, `routing/ospf/area`, `routing/ospf/neighbor`, `routing/id`, `ip/address` |
| ospfNbr | `routing/ospf/neighbor`, `routing/ospf/interface`, `routing/ospf/instance`, `routing/ospf/area`, `routing/id`, `ip/address` |
| inventory | `system/routerboard` (absent on CHR), `system/resource`, `system/health`, `interface/ethernet/monitor` |
| time | `system/ntp/client`, `system/clock` |
| mlag | `interface/bridge/mlag` (before 7.22) or `interface/bridge` (7.22+), `interface/bonding`, `interface` |
| evpnVni | `interface/vxlan`, `interface/vxlan/vteps`, `interface/vxlan/fdb`, `interface/bridge`, `interface/bridge/port`, `routing/bgp/evpn`, `interface/bridge/vlan` |
| devconfig | `/export terse` over SSH |

### Normalization notes

- The `main` routing table / VRF is reported as `default`; other tables keep their names.
- Only active (FIB-selected) routes are stored. ECMP routes, which RouterOS lists as separate
  rows, are merged into one route with multiple next hops.
- VLANs are built from bridge VLAN filtering (operational `current-tagged`/`current-untagged`
  membership, including dynamic PVID entries) plus VLAN interfaces. A bridge without
  `vlan-filtering=yes` reports no VLANs. The bridge itself (its CPU port, listed in
  `current-tagged`) is not reported as a VLAN member, as for Cumulus/Linux. Legacy switch-chip VLAN tables
  (`/interface ethernet switch vlan`) are not read.
- Bridge member ports report `master` as `bridge`, regardless of the bridge's name, like other
  platforms. VLAN interfaces are type `vlan` with their VLAN id.
- Ethernet `speed` (Mbps) comes from the monitor `rate` (`100Mbps`, `1Gbps`, `2.5Gbps`, `10Gbps`,
  ...). Ports without link report no rate and keep the "missing speed" value (-1). Virtual NICs
  on CHR may report `link-ok` with no rate (seen on CHR 7.19.6: one NIC without rate, one at
  `10Gbps`); they get speed 0 ("no speed"), like other virtual platforms. Virtual interfaces
  (EoIP, GRE, VXLAN, veth, ...) have speed 0, also as bond members. A bond's speed is the sum
  of its physical members that are up; a bond of only virtual members (e.g. EoIP) has speed 0.
- Interface status change times use `last-link-up-time`/`last-link-down-time`, converted from
  device local time with the current GMT offset from `system/clock`.
- BGP peers are listed from configured connections, so down and disabled (`adminDown`) peers
  appear even without a session, with one row per address family of the connection's `afi`
  (`ip` is ipv4 unicast, `ipv6` ipv6 unicast). An established session (`routing/bgp/session`, one per address
  family, reported in `local.afi`) gives one `Established` row for that afi/safi with the
  session's local/remote router id, `hold-time`, `keepalive-time`, `uptime` (to `estdTime`, the
  millisecond part is dropped) and `prefix-count` as `pfxRx`. `nhSelf` and `defOriginate` come from
  `nexthop-choice=force-self` and `output.default-originate`. The VRF is that of the connection
  (`main` is `default`). Peers without a session take `routerId` from the configuration, as
  RouterOS does: the connection's `router-id`, else its instance's (`routing/bgp/instance`,
  7.20+) or its first template's, else the default `routing/id` of the VRF (`main` for the default
  VRF; per-VRF dynamic ids are assumed to be named after the VRF). Names of `routing/id` entries
  are resolved to the address. Sent prefix counts, update counters and BGP attributes are not available
  from REST.
- OSPF: only OSPFv2 is reported, as for other platforms. Instances with `version=3` and their
  interfaces and neighbors are skipped. RouterOS neighbor rows have no interface field, so
  `ifname` is the interface of the same instance whose subnet (`ip/address`) contains the neighbor
  address. Instance router ids that name a `routing/id` entry are resolved to the address.
  Neighbor `state` is lowercased (`full`), `lastUpTime` and `lastChangeTime` are the time the
  adjacency (`adjacency` duration) started. Passive `/32` interfaces get network type `loopback`,
  as the `ospf assert` expects. RouterOS lists one OSPF interface per address; like other
  platforms SuzieQ stores one per port, whose `ipAddress` is the lowest active (non-passive)
  address, else the lowest address (RouterOS has no primary address). The port is passive only if
  all its addresses are.
- Routes: `blackhole` routes have action `drop`, `unreachable` and `prohibit` routes action
  `reject` (SuzieQ vocabulary, as on other platforms); the RouterOS type is kept as the outgoing
  interface.
- Routes: the REST `ip/route` and `ipv6/route` rows only carry protocol flags (`bgp`, `ospf`,
  `static`, ...) and no attributes, so `protocol` is known but `metric` and `asPathList` are not
  filled (per-protocol attributes are in `routing/route`, which also lists candidate routes and has
  the same volume, so it is not polled). The requests are trimmed with `.proplist` to the fields
  used.
- CHR (x86 virtual routers) has no `system/routerboard`: `device` and `inventory` take the model
  from `system/resource` `board-name`, and report no serial number or firmware version.
  `system/health` answers a single object on CHR, which is ignored.
- Inventory lists SFP cages as `xcvr` entries named after the interface (e.g. `sfp-sfpplus1`): `present` with `vendor`
  (`sfp-vendor-name`), `model` and `partNum` (`sfp-vendor-part-number`), `serial`, `version`
  (`sfp-vendor-revision`) and `partType` (`sfp-type`), or `absent` for an empty cage. Optical
  diagnostics (temperature, rx/tx power) are not stored. Power supplies come only from
  `psuN-*` health sensors (e.g. CRS328 `psu1-voltage`/`psu2-voltage`); a plain `voltage` sensor
  is the board input voltage and creates no power entry.
- MAC table: VXLAN-learned hosts take `remoteVtepIp` from `remote-ip` (`remote-address` is
  accepted too).
- LLDP: `ip/neighbor` mixes LLDP, CDP and MNDP. MNDP reports the peer port as
  `<bridge>/<port>` or `<bridge>/<bond>/<port>`; the last segment is the peer port. The lldp
  table is keyed on the local interface only (all platforms), so on a port with several
  neighbors (bridged EoIP tunnels, VLAN interfaces, shared segments) all neighbors are stored but
  `sq lldp show`/`topology` show one of them per port.

### MLAG and EVPN notes

!!! warning
    The `mlag` and `evpnVni` tables for RouterOS are **not validated** against a device with MLAG or
    EVPN configured. They are implemented from the MikroTik documentation and covered by unit tests
    built from documented output shapes only. Treat their output as beta and report discrepancies.

- MLAG exists only on some hardware (CRS3xx, CCR2116/2216). On other models, such as the RB3011,
  `interface/bridge/mlag` answers HTTP 500; SuzieQ treats that as "no MLAG" rather than a polling
  failure. When MLAG is not configured (bridge or peer-port `none`) no record is stored.
- The MLAG operational state (`mlag-state`, `mlag-active-role`) is only available through the
  `monitor` action of the bridge, which SuzieQ does not poll for MLAG yet. Without it the state is inferred: `active`
  when the peer-port is running, `dead` otherwise, and `role` stays empty. Bonds with an `mlag-id`
  are counted as dual ports when running and error ports otherwise; single ports cannot be
  detected. If a RouterOS release returns `mlag-state`/`mlag-active-role` on `interface/bridge`
  they are used.
- One L2 VNI is reported per enabled local VXLAN interface (`interface/vxlan`), so static VXLAN
  without EVPN is visible too. A VNI covered by an enabled `routing/bgp/evpn` entry (EVPN exists
  since RouterOS 7.20beta2; before it the menu is absent) takes that entry's VRF. Like on Linux and
  EOS, `replicationType` is `ingressBGP` (head-end replication, there is no separate static value)
  unless the interface has a multicast `group`. The remote VTEPs come from `interface/vxlan/vteps`
  and `interface/vxlan/fdb`, `numMacs` counts the distinct remote MACs in that FDB and `priVtepIp` is
  the `local-address`. `state` is `up` when the interface is running; disabled interfaces are not
  reported. The VLAN is the PVID of the interface's bridge port when that bridge has
  `vlan-filtering=yes`, else the lowest `bridge/vlan` entry listing the interface, else 0. RouterOS
  has no L3 VNI.
- The MLAG and EVPN field names come from the MikroTik documentation; they are not yet validated
  against a device that has MLAG or EVPN configured.

### Limitations

- RouterOS v6 is not supported.
- BGP sessions and OSPFv2 adjacencies were validated against a production CHR (RouterOS 7.19.6)
  with eBGP and iBGP IPv4/IPv6 sessions and four OSPF neighbors. Other session types (VPN,
  EVPN, route reflector clients, multi-afi sessions) were implemented from the MikroTik
  documentation only. OSPFv3 is not reported.
- Full BGP tables: `ip/route` and `ipv6/route` return every route in a single REST reply and
  RouterOS has no server-side time limit, but it is slow. Measured on a CHR with one IPv6 full
  table (253,000 prefixes, 60 MB trimmed reply): about 52 s to fetch (57 s in a standalone
  request; 66 s and 87 MB without `.proplist`), then about 60 s for SuzieQ to process it, 113 s in
  total. The poller command timeout is the service period minus 5 s, so the default 60 s period
  is too short for such a router. Use a poller period of at least 180 s (300 s to be
  comfortable), or exclude the table with `-x routes` (or `-x routes` in the services list) for
  full-table devices.
- `devconfig` assumes SSH on port 22.
