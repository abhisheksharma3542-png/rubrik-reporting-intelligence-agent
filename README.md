# Rubrik Reporting Intelligence Agent (Pilot)

A read-only, autonomous AI agent designed to investigate Rubrik Security Cloud (RSC) data and answer operational triage questions (e.g., "What needs attention today?"). 

This pilot was built to satisfy the **PEO "Agentic Minimum"** checklist.

## 🏗️ Architecture
```mermaid
graph TD
    %% Define styles
    classDef ui fill:#e1f5fe,stroke:#0288d1,stroke-width:2px;
    classDef agent fill:#fff3e0,stroke:#f57c00,stroke-width:2px;
    classDef mcp fill:#e8f5e9,stroke:#388e3c,stroke-width:2px;
    classDef data fill:#f3e5f5,stroke:#8e24aa,stroke-width:2px;

    %% UI Layer
    User((User)) -->|Asks Question| UI[Streamlit UI<br/>app.py]
    UI -->|Chat History| AgentEngine
    UI -->|Adds Notes| Memory[(Operator Memory<br/>notes.json)]
    
    %% Agent Layer
    subgraph Agent [Agentic Loop - agent.py]
        AgentEngine[Reason / Act Loop] <--> Guardrails[Guardrails<br/>Verify & Review]
        AgentEngine <--> Evidence[(Evidence Ledger<br/>E1, E2, E3)]
    end
    
    %% MCP Layer
    AgentEngine -->|JSON-RPC| MCP[MCP Layer<br/>mcp_layer.py]
    MCP -->|tools/call| Tools[Tools<br/>tools.py]
    
    %% Data Layer
    Tools -->|Reads| CSV[(Synthetic Data<br/>CSVs)]
    
    %% Cost Tracking
    AgentEngine -.->|Token Count| Usage[Usage Tracker<br/>usage.py]
    Usage -.->|Calculates Cost| UI

    %% Apply classes
    class UI ui;
    class AgentEngine,Guardrails,Evidence agent;
    class MCP,Tools mcp;
    class Memory,CSV data;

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