import React, { createContext, useState, useContext, useEffect, useCallback, useRef } from 'react';
import { useCompany } from './CompanyContext';
import { useAuth } from './AuthContext';
import api from '../services/api';

const TeamContext = createContext({});
export const useTeam = () => useContext(TeamContext);

export function TeamProvider({ children }) {
  const { currentCompany } = useCompany();
  const { currentUser } = useAuth();
  const companyId = currentCompany?.id;
  const [teams, setTeams] = useState([]);
  const [currentTeam, selectTeam] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const generation = useRef(0);
  const fetchTeams = useCallback(async () => {
    const request = ++generation.current;
    setError('');
    if (!companyId || !currentUser) { setLoading(false); return; }
    setLoading(true);
    try {
      const { data } = await api.get('/teams', { headers: { 'X-Company-ID': companyId } });
      if (request !== generation.current) return;
      setTeams(data.teams);
      selectTeam(old => data.teams.find(team => team.id === old?.id) || data.teams[0] || null);
    } catch {
      if (request === generation.current) setError('Could not load teams.');
    } finally {
      if (request === generation.current) setLoading(false);
    }
  }, [companyId, currentUser]);
  useEffect(() => {
    setTeams([]);
    selectTeam(null);
    fetchTeams();
    return () => { generation.current++; };
  }, [fetchTeams]);
  return <TeamContext.Provider value={{ teams: teams.filter(team => team.company_id === companyId), currentTeam: currentTeam?.company_id === companyId ? currentTeam : null, setCurrentTeam: selectTeam, loading, error, refreshTeams: fetchTeams }}>
    {children}
  </TeamContext.Provider>;
}
