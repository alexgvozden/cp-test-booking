# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses
calendar-style releases.

## [Unreleased]

### Fixed

- Staff customer history shows a dash for the first visit when a customer has
  no attended appointments yet.
- The home page loads quickly again by reusing each treatment and therapist's
  next free appointment instead of searching the whole booking window twice.
- The treatment finder on the home page now handles searches and filters that
  match no treatments without stopping before the empty-state message appears.
- Treatment icons on the treatment detail page now load from the current picture
  folder.

### Added

- Public website for Linden Physiotherapy & Massage: home page with treatments,
  prices, therapists and opening hours, and a page for each treatment.
- Online booking in five steps (treatment, therapist or any available, day, free
  time, contact details), with confirmation page and email.
- Manage link on every booking to view, change or cancel free of charge until
  24 hours before the appointment.
- Customer sign-in and "My bookings" page.
- Staff area: day view and week view by therapist, mark as arrived or missed,
  cancel bookings, block out time for a therapist, room or the whole practice,
  customer search and history, and an outbox of every mail sent.
- Reminder mails a day before and thank-you mails after appointments, sent by
  the background worker and stored for staff to read.
- PostgreSQL exclusion constraints preventing a therapist or room being booked
  twice, including the ten-minute changeover between treatments.
- Starter data command (3 therapists, 8 treatments, 40 customers, about 150
  bookings from four weeks back to four weeks ahead) and Django admin for the
  practice owner.
- Docker image and GitHub Actions workflow for tests, image build and publish.
- Treatment finder on the home page: filter by treatment type or search, with
  the next available appointment for each treatment and therapist shown up to
  60 days ahead, and each therapist card showing when they are next free.
- Treatment icons tidied into `static/img/icons/`.
- When changing an appointment online, patients can update the note for their
  therapist at the same time.
- Customer history for staff now shows the first attended visit, a team note
  and a quick form to update the customer's phone number.
