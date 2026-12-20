# Server Monitor for Home Assistant

A native Home Assistant integration for watching servers and websites, modelled
on [PHP Server Monitor](https://github.com/phpservermon/phpservermon). Every
check result is an entity, so you can build automations, dashboards and
alerts with the tools Home Assistant already has.

## Installation

### HACS (custom repository)

1. In HACS, open the menu and choose **Custom repositories**.
2. Add `https://github.com/nuditarian/ha-server-monitor` with type **Integration**.
3. Install **Server Monitor** and restart Home Assistant.

### Manual

Copy `custom_components/server_monitor` into your `config/custom_components`
folder and restart Home Assistant.

## Adding a server

**Settings → Devices & services → Add integration → Server Monitor**, then pick
a check type. Each server you add becomes its own device.

| Check | What it does | PHP Server Monitor equivalent |
| --- | --- | --- |
| Ping | ICMP echo to a host | Ping |
| TCP port | Opens a TCP connection to host:port | Service |
| Website | HTTP(S) request with response checks | Website |

Settings for every check (editable later under **Configure**):

- **Check interval** and **timeout** (seconds).
- **Warning threshold**: how many failed checks in a row before the server is
  marked offline. Failures below the threshold report as `warning`, and the
  connectivity sensor stays on, so a single blip doesn't fire automations.
- **Pings per check** (ping only).

Website checks also have:

- **Request**: method (GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS), request
  body, request headers (`Name: value` per line), HTTP basic auth username and
  password, follow redirects, verify SSL certificate.
- **Response checks**: allowed status codes (`200-299, 301`, `2xx`), a content
  pattern (case-insensitive regex) that must or must not be found, a required
  response header (`Name` or `Name: regex`), and how many days before
  certificate expiry to warn.

## Entities

| Entity | Type | Checks | Notes |
| --- | --- | --- | --- |
| *Server name* | Connectivity binary sensor | all | Off once the warning threshold is reached. Attributes: status, consecutive failures, threshold, last error |
| Status | Enum sensor | all | `online`, `warning`, `offline` |
| Response time | Sensor (ms) | all | Average RTT for ping. Unknown when the check fails |
| Packet loss | Sensor (%) | ping | |
| HTTP status code | Sensor | website | |
| Last error | Diagnostic sensor | all | Why the last check failed |
| Consecutive failures | Diagnostic sensor | all | |
| Last online | Timestamp | all | Last successful check |
| Last offline | Timestamp | all | When the server last went offline |
| Outage duration | Duration | all | Length of the current outage while offline, otherwise of the last one |
| Uptime (24 hours / 7 days / 30 days) | Sensor (%) | all | Share of checks that weren't offline (warnings count as up) over a rolling window |
| Last check | Timestamp (disabled by default) | all | |
| SSL certificate expiry | Timestamp | https websites | Read even when the certificate is invalid |
| SSL certificate days remaining | Sensor (days) | https websites | |
| SSL certificate expiring | Problem binary sensor | https websites | On within the warning days |

Counters, last online/offline times, outage duration and uptime history
survive restarts. The certificate is
re-read at most once an hour.

## Automation examples

Notify when a server goes down, and when it comes back:

```yaml
automation:
  - alias: Server down
    triggers:
      - trigger: state
        entity_id: binary_sensor.nas
        to: "off"
    actions:
      - action: notify.mobile_app_phone
        data:
          title: "{{ trigger.to_state.name }} is offline"
          message: "{{ state_attr('binary_sensor.nas', 'last_error') }}"

  - alias: Server recovered
    triggers:
      - trigger: state
        entity_id: binary_sensor.nas
        from: "off"
        to: "on"
    actions:
      - action: notify.mobile_app_phone
        data:
          message: "{{ trigger.to_state.name }} is back online"
```

Warn on slow responses:

```yaml
triggers:
  - trigger: numeric_state
    entity_id: sensor.example_com_response_time
    above: 2000
    for: "00:05:00"
```

## Not included

PHP Server Monitor's notification channels, users and status pages are left to
Home Assistant itself (notify actions, users, dashboards). Long-term history
and graphs come from the recorder.

## Development

```bash
pip install -r requirements_test.txt
pytest
```
