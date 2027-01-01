name: Auto-Post YouTube Shorts

on:
  # Runs 6 times a day (IST), just after each Drive filename time, plus
  # two catch-up slots so a backlog clears instead of growing:
  #   07:15 IST (01:45 UTC) - morning file (filename ~07-02 to 07-12)
  #   09:30 IST (04:00 UTC) - catch-up
  #   12:10 IST (06:40 UTC) - afternoon file (filename ~11-52 to 12-00)
  #   15:00 IST (09:30 UTC) - catch-up (also covers ~13-08 filenames)
  #   17:40 IST (12:10 UTC) - evening file (filename ~17-30)
  #   20:20 IST (14:50 UTC) - night file (filename ~20-08 to 20-11)
  # The bot uploads the oldest due file per run (MAX_UPLOADS_PER_RUN=1)
  # and caps at 6 uploads/day (YouTube API quota: 10,000 units/day,
  # 1,600 per upload). New production is 4/day, so the extra 2 slots
  # clear any queued backlog within a couple of days; once caught up,
  # each file posts at the first run after its filename time.
  schedule:
    - cron: "45 1 * * *"
    - cron: "0 4 * * *"
    - cron: "40 6 * * *"
    - cron: "30 9 * * *"
    - cron: "10 12 * * *"
    - cron: "50 14 * * *"
  workflow_dispatch:
    inputs:
      dry_run:
        description: "Test parsing without uploading to YouTube"
        required: false
        default: "false"
        type: choice
        options:
          - "false"
          - "true"

permissions:
  contents: write

# Never run two uploads at once: overlapping runs could both read the
# same posted_log.json and upload the same file twice.
concurrency:
  group: post-shorts
  cancel-in-progress: false

jobs:
  post-shorts:
    runs-on: ubuntu-latest

    steps:
      - name: Checkout repository
        uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"
          cache: "pip"

      - name: Install dependencies
        run: pip install -r requirements.txt

      - name: Restore Google OAuth credentials from Secrets
        env:
          GOOGLE_CREDENTIALS_JSON: ${{ secrets.GOOGLE_CREDENTIALS_JSON }}
          GOOGLE_TOKEN_JSON: ${{ secrets.GOOGLE_TOKEN_JSON }}
        run: |
          if [ -z "$GOOGLE_CREDENTIALS_JSON" ] || [ -z "$GOOGLE_TOKEN_JSON" ]; then
            echo "ERROR: Missing GOOGLE_CREDENTIALS_JSON or GOOGLE_TOKEN_JSON secret."
            exit 1
          fi
          printf '%s' "$GOOGLE_CREDENTIALS_JSON" > credentials.json
          printf '%s' "$GOOGLE_TOKEN_JSON" > token.json

      - name: Run YouTube Shorts bot
        env:
          DRIVE_FOLDER_LINK: ${{ secrets.DRIVE_FOLDER_LINK }}
          BOT_TIMEZONE: "Asia/Kolkata"
          YOUTUBE_PRIVACY: "public"
          SCHEDULE_FUTURE: "false"
          MAX_UPLOADS_PER_RUN: "1"
          DAILY_UPLOAD_LIMIT: "6"
        run: |
          if [ "${{ inputs.dry_run }}" = "true" ]; then
            python drive_to_youtube_shorts_bot.py --dry-run
          else
            python drive_to_youtube_shorts_bot.py
          fi

      - name: Clean up secret files
        if: always()
        run: rm -f credentials.json token.json

      # always(): even if the bot step fails part-way (e.g. quota error
      # after a successful upload), the log of what did upload must be
      # saved, or the next run would upload the same file again.
      - name: Save updated posted_log.json
        if: always() && inputs.dry_run != 'true'
        run: |
          if [ -f posted_log.json ] && [ -n "$(git status --porcelain posted_log.json)" ]; then
            git config user.name "github-actions[bot]"
            git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
            git add posted_log.json
            git commit -m "Update posted_log.json [skip ci]"
            git push
          else
            echo "No new uploads to record."
          fi
