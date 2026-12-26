# Picture edition: setup

Your n8n workflows stay as they are (same event, same callback). Only the GitHub repo changes.

## 1. Cloudflare (free, no card needed)
1. Sign up at dash.cloudflare.com.
2. Open Workers AI > Use REST API. Copy the **Account ID** and create an **API token**.

## 2. GitHub secrets
Repo > Settings > Secrets and variables > Actions > New repository secret:
- `CF_ACCOUNT_ID`
- `CF_API_TOKEN`
- `GEMINI_API_KEYS` (your keys, comma separated, no spaces)

## 3. Upload files
Upload `make_video.py` and replace `.github/workflows/render.yml`.
Keep `pipeline3d.py`, `requirements.txt`, `data/` and `assets/music/` (the new engine still uses them).
`render3d.mjs`, `engine/`, `package.json`, `package-lock.json` are no longer used.

## 4. Test
Actions > Render video (pictures) > Run workflow, leave `series` empty. Open Releases when it is green.
Try `style` = `cinematic3d`, `realistic` or `illustrated`. To set your choice for n8n runs:
Settings > Secrets and variables > Actions > Variables > `STYLE`.

## 5. Better stories (optional, 2 minutes)
In BOTH n8n workflows open the **Build Request** node and paste this just above the line `const request_body = {`

```js
system += `
STORY CRAFT:
- Open in the middle of the most tense moment, with a concrete person doing something.
- Plant one question in the first two sentences and answer it only near the end.
- Tell it as cause and effect ("but", "so"), never "and then... and then".
- Give people clear wants, fears and mistakes, using only documented facts.
- Every sentence must be something a painter could draw: who, where, doing what.
- Use short, spoken sentences with dry wit where nobody is suffering. End by paying off the opening.`;
```

## Daily free limits
- Cloudflare: 10,000 units a day, reset 00:00 UTC (5 AM Pakistan). About 90 Short pictures (klein) or about 170 long-video pictures (schnell).
- A Short uses roughly 10 to 15 pictures plus a few for characters and thumbnail. A long video uses roughly 100 to 130.
- On a long-video day, make no more than 2 Shorts. If the limit runs out, after 5 AM open the failed run and press **Re-run failed jobs**; finished pictures are kept. Take the files from Releases (n8n will already have marked that run failed).
- To change quality or cost: `IMAGE_MODEL_SHORT` / `IMAGE_MODEL_LONG` in render.yml (`klein` = better and keeps faces consistent, `schnell` = cheaper).
