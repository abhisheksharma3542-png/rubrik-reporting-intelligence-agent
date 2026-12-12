import streamlit as st
import time
from datetime import datetime
import json
import usage
import agent
import memory

# --- Page Config ---
st.set_page_config(page_title="Rubrik Reporting Intelligence", page_icon="🛡️", layout="wide")

st.title("🛡️ Rubrik Reporting Intelligence Agent")
st.markdown("Ask a question about your Rubrik estate. The agent will investigate and provide a cited answer.")

# --- Initialize Session State for Chat ---
if "messages" not in st.session_state:
    st.session_state.messages = []
if "evidence" not in st.session_state:
    st.session_state.evidence = {}
if "usage_summary" not in st.session_state:
    st.session_state.usage_summary = {}

# --- Sidebar ---
with st.sidebar:
    st.header("Settings")
    st.info("This agent is read-only. No actions will be taken on your Rubrik cluster.")
    
    st.markdown("---")
    st.subheader("📝 Operator Memory")
    notes = memory.load_notes()
    if notes:
        for n in notes:
            st.caption(f"- {n['text']}")
    else:
        st.caption("No notes saved yet.")
        
    new_note = st.text_input("Add a note to remember:")
    if st.button("Save Note") and new_note:
        memory.add_note(new_note)
        st.rerun()

    st.markdown("---")
    st.subheader("💰 Cost Projection")
    if st.session_state.usage_summary:
        u = st.session_state.usage_summary
        st.metric("Tokens (In / Out)", f"{u['input_tokens']} / {u['output_tokens']}")
        
        # Calculate cost using the pricing config
        pricing = usage.load_pricing()
        rates = usage.rates_for(pricing, "Production model") # Projecting for a real API
        cost = usage.cost_usd(u['input_tokens'], u['output_tokens'], rates)
        st.metric("Projected API Cost", usage.money(cost))
        st.caption("Local run is $0. This shows what it would cost on a cloud API.")
    else:
        st.caption("Run the agent to see token usage.")

# --- Main Chat Area ---
# Display existing chat history
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

# Chat Input
if prompt := st.chat_input("Ask about your Rubrik estate..."):
    # Add user message to history
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    # Run agent
    with st.chat_message("assistant"):
        trace_placeholder = st.empty()
        
        # We build a live trace callback
        def on_event(e):
            if e["type"] == "step_start":
                trace_placeholder.info(f"Step {e['step']}: Thinking...")
            elif e["type"] == "tool_call":
                trace_placeholder.code(f"→ {e['tool']}({json.dumps(e['args'])})", language="bash")
            elif e["type"] == "tool_result":
                trace_placeholder.code(f"← {e['evidence_id']}: {e['summary']}", language="bash")
            elif e["type"] == "verify" and not e["ok"]:
                trace_placeholder.warning(f"⚠️ Guardrail: {e['message']}")
        
        with st.spinner("Agent is investigating..."):
            # Prepare history for the agent (excluding the current prompt which we pass separately)
            history = [{"role": m["role"], "content": m["content"]} for m in st.session_state.messages[:-1]]
            
            # Run the agent loop
            result = agent.run_agent(prompt, history=history, on_event=on_event)
            
            # Clear the live trace and show final answer
            trace_placeholder.empty()
            st.markdown(result.answer)
            
            # Save state
            st.session_state.messages.append({"role": "assistant", "content": result.answer})
            st.session_state.evidence = result.evidence
            st.session_state.usage_summary = result.usage_summary
            
            # Update the sidebar with new evidence
            with st.expander("🧠 View Evidence Ledger"):
                st.json({k: v["summary"] for k, v in result.evidence.items()})
                
            st.rerun() # Refresh to update cost panel in sidebar