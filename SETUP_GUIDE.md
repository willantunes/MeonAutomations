# ⚙️ OutSystems Weekly Posts — Setup Guide
## One-time setup, ~10 minutes

---

## STEP 1 — Get Your API Keys

### Anthropic API Key
1. Go to: https://console.anthropic.com
2. Click "API Keys" → "Create Key"
3. Copy it — you'll need it in Step 3

### Notion Integration Token
1. Go to: https://www.notion.so/my-integrations
2. Click "+ New integration" → name it "MVP Weekly Posts"
3. Copy the "Internal Integration Secret"
4. **Important:** Open your Notion Content Pipeline database
   → click ••• (top right) → Connections → Connect to "MVP Weekly Posts"

---

## STEP 2 — Save the Script

Copy `outsystems_weekly_posts.py` to your home folder:
```
/Users/YOUR_USERNAME/outsystems_weekly_posts.py
```

---

## STEP 3 — Add Your Keys to the Script

Create a `.env` file in the project root with your keys:
```bash
cp .env.example .env
# Edit .env and add:
# GEMINI_API_KEY=your_key_from_aistudio.google.com
# NOTION_TOKEN=your_notion_integration_secret
```

---

## STEP 4 — Install Dependencies

```bash
pip3 install -r requirements.txt
python3 -m playwright install chromium
```

Or manually:
```bash
pip3 install duckduckgo-search playwright
python3 -m playwright install chromium
```

---

## STEP 5 — Test It Manually First

Run it once to make sure everything works:
```bash
python3 ~/outsystems_weekly_posts.py
```

Expected output:
```
🚀 OutSystems Weekly Post Generator
   Monday, March 11 2026 – 08:00

📡 Fetching OutSystems community content...
🖼️  Collecting real images (RSS, Playwright, DuckDuckGo, AI)...
✍️  Asking Claude to write 3 blog posts in your voice...
   ✅ Claude generated 3 posts

📬 Pushing to Notion Content Pipeline...
   ✅ Post 1: Why I Stopped Using REST APIs Directly in ODC...
   ✅ Post 2: 5 OutSystems Forge Components I Recommend Every Week...
   ✅ Post 3: AI Agent Actions in ODC: A Real-World First Look...

✅ Done! Open Notion to review your 3 new posts.
```

---

## STEP 6 — Schedule it (Runs Every Monday 8am)

### 6a — Edit the plist file
Open `com.outsystems.mvp.weeklyposts.plist` and replace both instances of:
```
YOUR_USERNAME
```
with your actual macOS username (e.g. `joao`).

### 6b — Copy plist to LaunchAgents
```bash
cp ~/com.outsystems.mvp.weeklyposts.plist ~/Library/LaunchAgents/
```

### 6c — Load it
```bash
launchctl load ~/Library/LaunchAgents/com.outsystems.mvp.weeklyposts.plist
```

### 6d — Verify it's registered
```bash
launchctl list | grep outsystems
```
You should see: `com.outsystems.mvp.weeklyposts`

---

## MANAGING THE SCHEDULE

**Pause/stop:**
```bash
launchctl unload ~/Library/LaunchAgents/com.outsystems.mvp.weeklyposts.plist
```

**Resume:**
```bash
launchctl load ~/Library/LaunchAgents/com.outsystems.mvp.weeklyposts.plist
```

**Check logs:**
```bash
cat ~/outsystems_posts_log.txt
cat ~/outsystems_posts_error.txt
```

**Run manually anytime:**
```bash
python3 ~/outsystems_weekly_posts.py
```

---

## WHAT HAPPENS EVERY MONDAY

1. Script wakes up at 8am
2. Scrapes OutSystems community forum, blog, and ODC release notes
3. Collects real images (RSS, Playwright, DuckDuckGo, AI-suggested queries)
4. Sends context to Claude with your Voice & Style Guide
5. Claude writes 3 full blog posts (650-900 words each) in your voice
6. Image curation agent picks the best images for each post
7. All 3 land in Notion as **"🔍 Reviewing"**
8. You spend 15 min reviewing → change status to **"✅ Ready to Publish"** → post

---

## TUNING YOUR VOICE

Open this Notion page anytime to change how Claude writes:
https://www.notion.so/320f6c8655918173a23dcbb737ddab21

Changes take effect on the next Monday run automatically.

---

## COSTS

- **Anthropic API:** ~$0.10–0.20 per week (3 long posts with context)
- **Notion:** Free tier is fine
- **Hosting:** $0 — runs on your Mac
