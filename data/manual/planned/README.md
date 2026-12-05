# Planned transfers

FPL hides transfers for the next gameweek until its deadline, so the dashboard
can't see a transfer I've just made. A small JSON file here tells the pipeline
about it. The dashboard's **Squad picker → Make transfers → Save for the next
refresh** button writes the file for me; saving it starts a data refresh.

```json
{
  "gameweek": 15,
  "saved_at": "2026-12-06T00:10:00Z",
  "transfers": [{"out": "Rogers", "in": "Barnes"}]
}
```

- `out` / `in`: FPL player id or name ("Barnes", or "Barnes (NEW)" if two players share it).
- List every transfer since the current gameweek's team; only the newest file is used.
- Files for a gameweek whose deadline has passed are ignored (FPL shows the real team then), so old files can stay or be deleted.
