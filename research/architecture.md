# One calendar per process

The host supplies one schedule and one OAuth grant. The browser sees available start times and chooses how to display them. The server enforces the host’s hours, notice period and booking horizon. Calendar events store the guest details.

- [Google free/busy](https://developers.google.com/workspace/calendar/api/v3/reference/freebusy/query) supplies busy intervals. A slot ending exactly when another meeting starts is valid.
- [Event creation](https://developers.google.com/workspace/calendar/api/v3/reference/events/insert) requests guest updates and a Meet conference. A stable event ID lets the same guest retry a request after a lost response.
- [Conference creation](https://developers.google.com/workspace/calendar/api/v3/reference/events) can be pending. The page waits for the video link before showing confirmation.
- [Conditional requests](https://developers.google.com/workspace/calendar/api/guides/version-resources) guard edits and cancellations against concurrent changes.

A single writer checks availability again before a booking or move. In-memory holds cover a short delay before free/busy reflects recent writes. Running multiple replicas for the same calendar would require shared coordination. Changes from external calendar clients can still race a booking.
