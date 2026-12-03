import React, { useEffect, useRef, useState } from 'react';
import { useTeam } from '../context/TeamContext';
import api from '../services/api';

export default function BlockerManagement() {
  const { currentTeam } = useTeam();
  const [status, setStatus] = useState('active');
  const [priority, setPriority] = useState('');
  const [revision, refresh] = useState(0);
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const pending = useRef(false);
  const teamId = currentTeam?.id;

  useEffect(() => {
    if (!teamId) return;
    const controller = new AbortController();
    const options = { params: { team_id: teamId, status, priority }, signal: controller.signal };
    setError('');
    setResult(null);
    Promise.all([api.get('/blockers', options), api.get('/blockers/stats', options)])
      .then(([list, totals]) => {
        if (!controller.signal.aborted) setResult({ items: list.data.blockers, stats: totals.data.stats });
      })
      .catch(() => { if (!controller.signal.aborted) setError('Could not load blockers.'); });
    return () => controller.abort();
  }, [teamId, status, priority, revision]);

  async function change(blocker, action, data = {}) {
    if (pending.current) return;
    pending.current = true;
    setBusy(blocker.id);
    setError('');
    try {
      await api.post(`/blockers/${blocker.id}/${action}`, data);
      refresh(n => n + 1);
    } catch (err) {
      setError(err.response?.data?.error || 'Could not update this blocker.');
    } finally {
      pending.current = false;
      setBusy('');
    }
  }

  if (!teamId) return <p>Select a team to view blockers.</p>;
  return <section className="max-w-4xl mx-auto space-y-5">
    <h1 className="text-2xl font-bold">Team blockers</h1>
    {result && <p>{result.stats.active_total} active · {result.stats.high_total} high priority · {result.stats.resolved_month} resolved this month · {result.stats.blocker_rate == null ? 'No standups yet' : Math.round(result.stats.blocker_rate) + '% of standups report blockers'}</p>}
    <div className="flex flex-wrap gap-4">
      <label>Status <select value={status} onChange={e => setStatus(e.target.value)}><option value="active">Active</option><option value="resolved">Resolved</option></select></label>
      <label>Priority <select value={priority} onChange={e => setPriority(e.target.value)}><option value="">All</option>{['low','medium','high'].map(level => <option key={level}>{level}</option>)}</select></label>
    </div>
    {error && <p role="alert">{error} <button className="underline" onClick={() => refresh(n => n + 1)}>Retry</button></p>}
    {!result && !error && <p role="status">Loading blockers…</p>}
    {result?.items.length === 0 && <p>No blockers match these filters.</p>}
    {result?.items.map(item => <article key={item.id} className="rounded-lg border bg-white p-5 space-y-3">
      <h2 className="font-semibold">{item.context || item.text || item.description || item.keyword}</h2>
      <p className="text-sm">{item.user_email} {item.escalated && '· Escalated'}</p>
      {item.ai_analysis && <p>{item.ai_analysis}</p>}
      {Array.isArray(item.ai_suggestions) && <ul className="list-disc pl-5">{item.ai_suggestions.map((s,i) => <li key={i}>{s}</li>)}</ul>}
      {status === 'active' && <fieldset disabled={Boolean(busy)} className="flex flex-wrap items-center gap-4">
        <label>Priority <select value={item.severity} onChange={e => change(item,'priority',{severity:e.target.value})}>{['low','medium','high'].map(level => <option key={level}>{level}</option>)}</select></label>
        <button className="underline" onClick={() => change(item,'resolve')}>Resolve</button>
        {!item.escalated && <button className="underline" onClick={() => change(item,'escalate')}>Escalate</button>}
        <button className="underline" onClick={() => change(item,'analyze')}>Analyze with AI</button>
        {busy === item.id && <span role="status">Updating…</span>}
      </fieldset>}
    </article>)}
  </section>;
}
