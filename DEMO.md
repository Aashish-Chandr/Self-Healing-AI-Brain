# Demo Script — Self-Healing AI Infrastructure Brain

**Duration: 8 minutes**

## Setup (before demo)

```bash
# Start all services
docker-compose up -d

# Initialize platform (trains model, seeds incident history)
./scripts/init_platform.sh

# Start traffic simulator in background
python scripts/traffic_simulator.py --rps 10 --drift-start 999 &
```

Open two browser windows:
- **Left**: Grafana dashboard → http://localhost:3000 (admin/admin)
  - Navigate to: Dashboards → ML Platform → "Self-Healing AI Infrastructure Brain"
- **Right**: Agent logs: `docker logs -f self-healing-agent`

---

## Demo Flow

### Minute 0–1: Show the healthy system

> "This is a fraud detection ML system running in production. The Grafana dashboard shows everything healthy — drift score near zero, latency under 50ms, all pods running."

Point to:
- Green drift score gauge (PSI ≈ 0.03)
- Flat latency graph (p95 ≈ 30ms)
- 2/2 pods ready

> "The self-healing agent is subscribed to a Kafka event stream. It's watching everything."

---

### Minute 1–2: Inject chaos

```bash
# In a new terminal — run the full chaos scenario
python scripts/chaos_injector.py full
```

This simultaneously:
1. Publishes a critical drift alert (PSI=0.28) to Kafka
2. Kills a model server pod
3. Renames a column in the feature store database

> "I'm now injecting three simultaneous failures — the kind of thing that would wake up an on-call engineer at 3 AM."

---

### Minute 2–4: Watch the agent investigate

Switch to the agent logs window. You'll see:

```
{"event": "incident_started", "event_type": "model_drift_critical"}
{"event": "executing_tool", "tool": "search_incident_history"}
{"event": "executing_tool", "tool": "get_model_metrics"}
{"event": "executing_tool", "tool": "get_recent_logs"}
{"event": "executing_tool", "tool": "get_model_registry_info"}
{"event": "executing_tool", "tool": "get_kubernetes_status"}
```

> "The agent is following its investigation protocol. First it searches incident history — it finds a similar schema change incident from before. Then it gathers metrics, reads logs, checks the model registry, and inspects Kubernetes."

Point to the Grafana dashboard:
- Drift score climbing
- Error rate spiking (feature store errors)
- Pod count dropping to 1

---

### Minute 4–5: Agent decides and acts

The agent's reasoning log shows:

```
"Root cause analysis: The logs show 'column feature_v1 does not exist' errors 
from the feature store. This matches a schema change pattern. The current model 
is receiving malformed features, causing both the drift score spike and the 
prediction errors. Incident history shows a similar event was resolved by 
rollback + schema fix PR.

Proposed action: 
1. Rollback model to v2 (last known good) — HIGH RISK, requesting approval
2. Open GitHub PR with schema migration fix — LOW RISK, executing immediately"
```

> "The agent has diagnosed the root cause — a schema change broke the feature store. It's proposing a two-step fix: rollback the model immediately, then open a PR for the schema fix."

---

### Minute 5–6: Human approval (Slack)

If Slack is configured, you'll see a message in #ml-oncall:

```
🔴 Self-Healing Agent — Approval Required
Action Type: rollback_model
Risk Level: HIGH
Proposed Action: Roll back model 'fraud_detection' from v3 to v2
Agent Reasoning: Schema change detected in feature store...
[✅ Approve] [❌ Reject] [💬 Ask Agent]
```

> "For high-risk actions like rollbacks, the agent asks for human approval. This is intentional — we want humans in the loop for production changes."

Click **Approve** in Slack (or the agent auto-approves after timeout for demo).

---

### Minute 6–7: Watch recovery

Back on Grafana:
- Error rate drops immediately after rollback
- Pod count returns to 2/2
- Drift score starts declining

Agent log shows:
```
{"event": "executing_tool", "tool": "rollback_model", "result": "success, v3→v2"}
{"event": "executing_tool", "tool": "open_github_pr", "result": "PR #42 created"}
{"event": "executing_tool", "tool": "store_incident_resolution"}
{"event": "incident_resolved", "resolution_time_minutes": 4.2}
```

> "The agent rolled back the model, opened a PR for the schema fix, and stored this incident in its memory. Next time this happens, it'll recognize the pattern immediately."

---

### Minute 7–8: Show the post-mortem

```bash
cat post_mortems/$(ls post_mortems/ | tail -1)
```

```markdown
# Post-Mortem: Schema Change Caused Model Drift

## Summary
A feature store schema change caused the fraud detection model to receive 
malformed features, resulting in a PSI drift score of 0.28 and elevated 
error rates. Resolved in 4.2 minutes via automated rollback.

## Timeline
- 03:42:00 — Drift alert fired (PSI=0.28)
- 03:42:05 — Agent began investigation
- 03:42:18 — Root cause identified: schema change
- 03:43:30 — Human approval received for rollback
- 03:43:45 — Model rolled back v3→v2
- 03:44:10 — Service restored, drift score declining
- 03:46:12 — Incident resolved

## Root Cause
Upstream data team renamed column feature_v1 → feature_v1_renamed without 
coordinating with ML team.

## Prevention Recommendations
1. Add schema change notifications to ML team Slack channel
2. Implement schema compatibility checks in CI pipeline
3. Add feature store schema version to model metadata
```

> "The agent wrote a complete post-mortem automatically. This gets committed to git, stored in the vector database, and annotated on the Grafana timeline."

---

## Key Talking Points

1. **End-to-end automation**: From alert to resolution in under 5 minutes, no human intervention required for diagnosis
2. **Institutional memory**: The vector database means the agent gets smarter with every incident
3. **Risk-aware**: High-risk actions require human approval — this is a feature, not a limitation
4. **Full observability**: Every decision is logged, explained, and annotated on the dashboard
5. **Production-grade**: Real Kubernetes, real MLflow, real Kafka — not a toy demo

---

## Cleanup

```bash
# Stop traffic simulator
pkill -f traffic_simulator.py

# Revert schema change if needed
python scripts/chaos_injector.py revert-schema

# Stop all services
docker-compose down
```
