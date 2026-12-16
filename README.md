# Registro timetable bot (runs entirely on GitHub Actions, free)

* Checks Registro every ~4 minutes and messages you the moment your timetable changes (changed day sent as an image).
* Morning timetable image, evening "which classes did you miss?" check-in.
* Leaves: type `missed` or just talk ("I skipped marketing yesterday") then choose personal leave or condonation.
  `/leave` and `/condonation` show the lists with dates and counts against each course's limit.
* `edit` changes attendance for any earlier day (pick a day or type "edit 10 dec" / "edit last friday"); tap a class, then personal leave, condonation, or attended.
* Anyone can use it: they message the bot their Registro email and then password. Every person has a separate login,
  timetable, limits and leave list; nothing is shared.
* Data lives encrypted (Fernet, key in the `SECRET_KEY` secret) on the `data` branch. Only ciphertext is stored.
* Ordinary sentences are understood by Gemini's free tier (optional `GEMINI_API_KEY` secret). The model sees only the
  message and that person's own course names, and can only pick from a fixed list of safe commands.

Setup / update: `bash setup.sh`.
