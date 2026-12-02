## MikroTik RouterOS support - beta feature

SuzieQ polls MikroTik devices running **RouterOS v7** through the RouterOS REST API
(`/rest/<menu>`), which returns JSON for every menu. RouterOS v6 has no REST API and is not
supported. Tested with RouterOS 7.15.2 (CRS328-24P-4S+) and 7.20 (RB3011UiAS).

The running configuration (`devconfig`) is the one exception: the REST API cannot return
`/export`, so SuzieQ runs `/export terse` over SSH (port 22) with the same credentials.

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
| device | `system/resource`, `system/routerboard`, `system/identity` |
| interfaces | `interface`, `ip/address`, `ipv6/address`, `interface/vlan`, `interface/bridge/port`, `interface/bonding`, `ip/vrf`, `system/clock` |
| routes | `ip/route`, `ipv6/route` |
| lldp | `ip/neighbor` (LLDP, CDP and MNDP discoveries) |
| arpnd | `ip/arp`, `ipv6/neighbor` |
| macs | `interface/bridge/host` |
| vlan | `interface/bridge`, `interface/bridge/vlan`, `interface/vlan` |
| bgp | `routing/bgp/connection`, `routing/bgp/session` |
| ospfIf | `routing/ospf/interface`, `routing/ospf/instance`, `routing/ospf/area` |
| ospfNbr | `routing/ospf/neighbor` |
| inventory | `system/routerboard`, `system/resource`, `system/health` |
| time | `system/ntp/client`, `system/clock` |
| mlag | `interface/bridge/mlag` (before 7.22) or `interface/bridge` (7.22+), `interface/bonding`, `interface` |
| evpnVni | `interface/vxlan`, `interface/vxlan/vteps`, `interface/vxlan/fdb`, `routing/bgp/evpn`, `interface/bridge/vlan` |
| devconfig | `/export terse` over SSH |

### Normalization notes

- The `main` routing table / VRF is reported as `default`; other tables keep their names.
- Only active (FIB-selected) routes are stored. ECMP routes, which RouterOS lists as separate
  rows, are merged into one route with multiple next hops.
- VLANs are built from bridge VLAN filtering (operational `current-tagged`/`current-untagged`
  membership, including dynamic PVID entries) plus VLAN interfaces. A bridge without
  `vlan-filtering=yes` reports no VLANs. Legacy switch-chip VLAN tables
  (`/interface ethernet switch vlan`) are not read.
- Bridge member ports report `master` as `bridge`, regardless of the bridge's name, like other
  platforms. VLAN interfaces are type `vlan` with their VLAN id.
- Ethernet speed is not available through REST GET (it needs `monitor`), so physical interfaces
  report the "missing speed" value.
- Interface status change times use `last-link-up-time`/`last-link-down-time`, converted from
  device local time with the current GMT offset from `system/clock`.
- BGP peers are listed from configured connections, so down and disabled (`adminDown`) peers
  appear even without a session.
- Inventory does not include SFP modules: their vendor and serial data are only available
  through the `monitor` command.

### MLAG and EVPN notes

- MLAG exists only on some hardware (CRS3xx, CCR2116/2216). On other models, such as the RB3011,
  `interface/bridge/mlag` answers HTTP 500; SuzieQ treats that as "no MLAG" rather than a polling
  failure. When MLAG is not configured (bridge or peer-port `none`) no record is stored.
- The MLAG operational state (`mlag-state`, `mlag-active-role`) is only available through the
  POST-only `monitor` command, which SuzieQ does not use. Without it the state is inferred: `active`
  when the peer-port is running, `dead` otherwise, and `role` stays empty. Bonds with an `mlag-id`
  are counted as dual ports when running and error ports otherwise; single ports cannot be
  detected. If a RouterOS release returns `mlag-state`/`mlag-active-role` on `interface/bridge`
  they are used.
- EVPN was added in RouterOS 7.20beta2; on older versions `routing/bgp/evpn` does not exist and
  no record is stored. One L2 VNI is reported per local VXLAN interface
  whose VNI is covered by an enabled `routing/bgp/evpn` entry. The remote VTEPs come from
  `interface/vxlan/vteps` and `interface/vxlan/fdb`, the VLAN from `bridge-pvid` or `bridge/vlan`
  membership. RouterOS has no L3 VNI yet.
- The MLAG and EVPN field names come from the MikroTik documentation; they are not yet validated
  against a device that has MLAG or EVPN configured.

### Limitations

- RouterOS v6 is not supported.
- BGP session details and OSPF neighbor fields were implemented from MikroTik documentation and
  have had limited validation against live sessions.
- `devconfig` assumes SSH on port 22.
