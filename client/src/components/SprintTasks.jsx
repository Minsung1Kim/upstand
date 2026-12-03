import React, { useState } from 'react';
import api from '../services/api';

export default function SprintTasks({ sprint, canManage, refresh }) {
  const [title, setTitle] = useState('');
  const [estimate, setEstimate] = useState(1);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function save(action) {
    setError('');
    setBusy(true);
    try {
      await action();
      await refresh();
    } catch (err) {
      setError(err.response?.data?.error || 'Could not save task.');
    } finally {
      setBusy(false);
    }
  }
  return <fieldset disabled={busy} className="mt-5 space-y-3">
    <legend className="font-semibold">Sprint tasks</legend>
    {error && <p role="alert">{error}</p>}
    {(sprint.tasks || []).map(task => <div key={task.id} className="flex flex-wrap items-center gap-3 border-b py-2">
      <span>{task.title} · {task.estimate ?? task.points ?? 1} pts</span>
      <select aria-label={'Status of ' + task.title} disabled={sprint.status === 'completed'} value={task.status} onChange={e => save(() => api.put('/tasks/' + task.id, { status: e.target.value }))}>
        <option value="todo">To do</option><option value="in_progress">In progress</option><option value="done">Done</option>
      </select>
      {canManage && sprint.status !== 'completed' && <button className="underline" onClick={() => { if (window.confirm('Delete this task?')) save(() => api.delete('/tasks/' + task.id)); }}>Delete task</button>}
    </div>)}
    {sprint.status !== 'completed' && <form className="flex flex-wrap items-center gap-2" onSubmit={e => {
      e.preventDefault();
      save(async () => { await api.post('/tasks', { sprint_id: sprint.id, title: title.trim(), estimate: Number(estimate) }); setTitle(''); });
    }}>
      <label>Task <input required value={title} onChange={e => setTitle(e.target.value)} /></label>
      <label>Points <input type="number" min="0" max="1000" required className="w-20" value={estimate} onChange={e => setEstimate(e.target.value)} /></label>
      <button className="underline" disabled={!title.trim()}>Add task</button>
    </form>}
  </fieldset>;
}
