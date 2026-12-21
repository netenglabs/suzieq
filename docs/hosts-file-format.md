# Hosts File

The hosts file format described on this page in earlier releases (a list of
`namespace` and `hosts` entries, with a `device=` parameter) is no longer
supported. Hosts are now listed in a `hosts` source of the
[inventory file](./inventory.md), which also describes the URL format and
credentials.

See the [inventory file page](./inventory.md#quick-start) for complete,
ready-to-use examples. A starting template is in `hosts-template.yml`.

!!! note
    Specify `devtype` only for REST (`https`) devices and PAN-OS devices. For
    devices polled over SSH, SuzieQ determines the device type automatically.
