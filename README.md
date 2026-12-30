# Custom Booking

A self-hosted appointment page for Google Calendar and Google Meet. Share `/book` on your own domain. Guests see free times in their time zone, pick a slot and receive a Google Calendar invitation. A private link lets them reschedule or cancel.

The service runs one calendar per instance. It uses FastAPI, a small browser interface and Google Calendar for storage. No separate database or frontend build is required.

## Run locally

Use Python 3.13 and a Google account that supports Meet on its primary calendar. Create a Google Cloud project with the Calendar API enabled and a desktop OAuth client. Keep the downloaded client file outside the checkout.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-connect.txt
cp profile.example.toml profile.toml
export BOOKING_PROFILE="$PWD/profile.toml"
```

Edit `profile.toml` before connecting. Set your public name, website, primary calendar email and IANA time zone. The example offers 30-minute calls on weekdays from 10 am to 4 pm, with two hours of notice and a 30-day window including today. Weekdays use Monday as 1. Use local dates such as `closed_dates = [2027-01-01]` for holidays.

Set `show_weekends = false` to display Monday through Friday and exclude weekend starts. Leave it on to display both weekend columns. The `weekdays` setting still controls which days can be booked.

Choose one booking window in your profile.

- `days_ahead = 30` uses a rolling 30-day window with a monthly calendar.
- `weeks_ahead = 2` shows the current week and the next two weeks together. Set it to any integer from 0 through 12. The window advances on Monday at midnight in the host time zone. Notice periods, busy times and closed dates still apply.

```sh
mkdir -p private
chmod 700 private
export BOOKING_CREDENTIALS="$PWD/private/google.json"
python connect.py /absolute/path/to/desktop-client.json "$BOOKING_CREDENTIALS"
python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

Open the consent URL on the same machine and select the account named in the profile. The helper verifies the primary calendar and Meet support before writing the credentials. Run it once per host. It refuses to overwrite an existing file.

Visit http://127.0.0.1:8000/book/ after starting the server. Without calendar access the page displays a retry option and the host’s email address. No reservations are accepted until Google can check the calendar.

## Run with Docker

After connecting the account, mount the profile and credentials read-only. The container runs as UID 65534. Grant that user read access to the two mounted files without making secrets publicly readable.

```sh
docker build -t custom-booking .
docker run --rm --read-only -p 127.0.0.1:8000:8000 \
  -v "$BOOKING_PROFILE:/run/profile.toml:ro" \
  -v "$BOOKING_CREDENTIALS:/run/google.json:ro" \
  -e BOOKING_PROFILE=/run/profile.toml \
  -e BOOKING_CREDENTIALS=/run/google.json custom-booking
```

For an existing site, forward `/book` and `/book/*` to the service without stripping the prefix. For a dedicated domain the root redirects to the booking page. Use HTTPS and apply request size and per-client rate limits at the reverse proxy. The service does not verify guest email ownership. Limit invitation abuse before opening a public endpoint.

## Privacy and operational limits

- The host email is public. Guest names, addresses and notes go to Google Calendar.
- Anyone with the private management link can change or cancel the meeting. Keep it out of analytics and support logs.
- Use one process and one replica per calendar. For another host, use a separate profile, credentials and instance. See [the design notes](research/architecture.md) for concurrency limits.
- A real booking sends an invitation. Test with a consenting recipient.

## Checks

```sh
python -m pip install pytest
python -m pytest -q
node --check app/booking.js
```

The tests exercise the schedule, simultaneous claims, request validation, invitation payload and unavailable-calendar behavior without sending invitations.
