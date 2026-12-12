# Rubrik Reporting Intelligence Agent (Pilot)

A read-only, autonomous AI agent designed to investigate Rubrik Security Cloud (RSC) data and answer operational triage questions (e.g., "What needs attention today?"). 

This pilot was built to satisfy the **PEO "Agentic Minimum"** checklist.

## 🏗️ Architecture

<img width="4331" height="6155" alt="image" src="https://github.com/user-attachments/assets/288cafa5-704f-44a2-a61f-7b566a764562" />



*   **Framework:** Custom ReAct Loop (Python)
*   **LLM:** `qwen3:8b` via Ollama (Local)
*   **UI:** Streamlit
*   **Protocol:** Simulated Rubrik MCP (Model Context Protocol)
*   **Data:** Synthetic CSV data mimicking RSC reports



## 🚀 Features
*   **Dynamic Tool Use:** The agent decides which of the 6 read-only tools to call based on the query.
*   **Evidence Ledger:** Every claim is backed by a citation (e.g., `[E1]`) linked to a real tool execution.
*   **Strict Guardrails:** 
    *   Blocks hallucinated hostnames.
    *   Forces coverage of all critical health areas (Failures, SLA, Gaps, Capacity).
    *   Reviewer step audits final drafts.
*   **Cost & Token Tracking:** Live token counting and API cost projections.
*   **Operator Memory:** Long-term memory to remember maintenance windows and suppress noise.

## 🛠️ Local Setup

**Prerequisites:** You must have Python 3.10+ and [Ollama](https://ollama.com/) installed on your machine.

1. **Download the local model:**
   Open your terminal and pull the 8B model (this is about 5GB):
   ```bash
   ollama pull qwen3:8b

##Set up the Python environment:
Navigate to the project folder and create a virtual environment:##
python3 -m venv .venv
source .venv/bin/activate

##Install the dependencies:##
pip install streamlit pandas ollama

##Run the application:#

streamlit run app.py
