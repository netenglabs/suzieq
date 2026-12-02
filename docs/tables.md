## Supported Tables and Devices

Tables are the most basic structure we store in the suzieq database.
A table is the data that is gathered by a service, for instance BGP
is the BGP data
that the bgp service collects from routers. To see what information is collected for each table, you can use the ```<table> describe``` (```bgp describe``` for example) via suzieq-cli to get the details. To see the list of tables, you can type ```help``` in suzieq-cli or run ```suzieq-cli --help```.


|         | Cumulus Linux | Arista EOS | Linux | Cisco NXOS | Juniper JunOS<sup>1<sup> | SONIC | IOSXR | IOS | IOSXE | PanOS | RouterOS<sup>4<sup> |
| :---------: | :---------------: | :------------: | :-------: | :------: | :-------: | :-------: | :-------: | :-------: | :-------: | :-------: | :-------: |
| Arpnd   |    yes        |      yes   | yes   | yes  |  yes  | yes | yes | yes | yes | yes | yes |
| BGP     | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes |
| Device  | yes | yes | yes | yes | yes |  yes | yes | yes | yes |  yes | yes |
| EvpnVni | yes | yes | no | yes<sup>2<sup> | yes | yes | no | no | no | no | beta<sup>6<sup> |
| Filesystem (fs) | yes | no | yes | no | yes | yes | yes | no | no | no | no |
| Interfaces | yes | yes | yes| yes | yes | yes | yes | yes | yes | yes | yes |
| Inventory | no | yes | no | yes | yes | no | no | no | no | no | yes |
| LLDP | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes |
| CDP  | no | no | no | yes | no | no | no | yes | yes | no | yes<sup>5<sup> |
| Macs |yes | yes | yes | yes | yes | yes | no | yes | yes | no | yes |
| MLAG | yes | yes | no | yes | no | no | no | no | no | no | beta<sup>7<sup> |
| Ospf |yes | yes | yes | yes | yes | yes | no | yes | yes | no | yes |
| Routes | yes | yes | yes | yes | yes<sup>3<sup> | yes | yes | yes | yes | yes | yes |
| sqPoller | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes |
| VLAN | yes | yes | yes | yes | yes | yes | no | yes | yes | no | yes |

1. Junos supported devices includes MX, QFX, QFX10K, EX, SRX, and EVO.
2. EVPN support for NXOS requires version 9.3.3 or above, please reach out if you're using older versions of NXOS
3. Junos devices are notoriously slow in responding with a large number of routes. On some older QFX5K and QFX10K, the numbers can be as low as 40K. Please use snapshot mode (--run-once=update) to get a sense of how long it takes to gather data. On MXes, we only gather connected routes for this reason. 
4. RouterOS v7 only, via the REST API. See the [RouterOS guide](./routeros-support.md).
5. RouterOS reports CDP, LLDP and MNDP neighbors together in the LLDP table.
6. **Not validated against a live device.** Implemented from MikroTik documentation only. RouterOS 7.20 or later, L2 VNIs only, from `/routing/bgp/evpn` and VXLAN.
7. **Not validated against a live device.** Implemented from MikroTik documentation only. CRS3xx/CCR2116/CCR2216 only; the state is inferred because the MLAG monitor needs a POST. See the [RouterOS guide](./routeros-support.md).
