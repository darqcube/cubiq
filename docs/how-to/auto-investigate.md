# Say how a platform should handle a device's alerts

The stack sends **every alert to every receiver**
([change-alerts.md](change-alerts.md#sending-alerts-somewhere)): which alert
matters to whom, and which one starts an investigation, is the connected
platform's decision, not the stack's.

The stack keeps the place to record that intent per device, as data in
Infrahub, so a platform can read it (through the Infrahub MCP server's
`get_device` and `list_devices`, or GraphQL) and decide with it. Each **Device**
answers two questions:

| Attribute | Question | Value | Unset or empty means |
|---|---|---|---|
| `alert_interfaces` | Which interfaces' faults count? | comma-separated `ifName` patterns, e.g. `Tu.*, Et0/1` | every interface |
| `alert_protocols` | Which routing protocols' faults count? | comma-separated: `bgp`, `ospf`, `isis`, `eigrp`, `rip` | every protocol the stack watches |
| `alert_handling` | Who investigates a fault that counts? | **auto**: investigated at once · **manual**: people are told and investigate · **off**: the platform takes no action | the platform's default |

A fault outside the two lists does not count: the platform records it, nothing
more. Use the lists to keep ordinary events out of a queue: an access port goes
"down" (admin-up, oper-down) every time a laptop is unplugged, so an access
switch lists its uplinks only, or is `off`.

A pattern is a regular expression for the **whole** name, as the device reports
it in IF-MIB `ifName`. IOS-XE reports short names (`Gi1`, `Tu2`, `Et0/1`). The
alerts these attributes are about: `DeviceUnreachable`, `InterfaceDown`,
`BGPPeerDown`, `OSPFNeighborDown` (BGP and OSPF are the protocols the stack
watches today).

Set them in the Infrahub UI (the device's page), or in the device's YAML:

```yaml
# source-of-truth/devices/<yours>.yml
- name: router1
  role: core-wan
  alert_handling: auto
  alert_interfaces: "Tu.*, Et0/1"
  alert_protocols: bgp, ospf
- name: switch1
  role: access
  alert_handling: manual
  alert_interfaces: "Gi1/0/48"      # its uplink only
```

```bash
make seed      # when the YAML changed
```

## Moving from 2.2 and earlier

Until 2.3.0 one Boolean said whether a device's alerts start an investigation:
`auto_investigate`, narrowed by `auto_investigate_interfaces` and
`auto_investigate_protocols`. They stay in the schema, deprecated: a platform
reads them only where `alert_handling` is unset (on: auto, with those lists;
off: the platform's default). Move a device by setting the three new attributes;
the old ones leave the schema in the next MAJOR.

1.x turned the old attributes into Alertmanager routes (an `investigate`
receiver). Since 2.0.0 there is no such receiver: every alert goes to `notify`
(the stack's own, `ALERT_WEBHOOK_URL`) and to `platform` (each connected
platform's, `agenticops.yml` `platforms.<name>.alert_webhook`).

## Maintenance

A silence in the Alertmanager UI stops both receivers. Set a device's `status`
to `maintenance` to stop polling it.
