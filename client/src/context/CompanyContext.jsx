// src/context/CompanyContext.js - Updated
import React, { createContext, useContext, useState, useEffect } from 'react';
import { useAuth } from './AuthContext';

import api from '../services/api';

const CompanyContext = createContext();
export const useCompany = () => useContext(CompanyContext);

export const CompanyProvider = ({ children }) => {
  const { currentUser } = useAuth();
  const [userCompanies, setUserCompanies] = useState([]);
  const [currentCompany, setCurrentCompany] = useState(null);
  const [loading, setLoading] = useState(true);

  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    setUserCompanies([]);
    setCurrentCompany(null);
    setError('');
    if (!currentUser) {
      setLoading(false);
      return;
    }
    setLoading(true);
    const key = `last_company_${currentUser.uid}`;
    api.get('/companies').then(({ data }) => {
      if (!active) return;
      const selected = data.companies.find(c => c.id === localStorage.getItem(key)) || data.companies[0];
      if (selected) localStorage.setItem(key, selected.id);
      else localStorage.removeItem(key);
      setUserCompanies(data.companies);
      setCurrentCompany(selected || null);
    }).catch(() => {
      if (active) setError('Could not load your companies. Reload to try again.');
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [currentUser]);

  const switchCompany = (company) => {
    localStorage.setItem(`last_company_${currentUser.uid}`, company.id);
    setCurrentCompany(company);
  };

  const saveCompany = async (path, payload) => {
    try {
      const { data } = await api.post(path, payload);
      const company = data.company;
      setUserCompanies(list => [...list.filter(item => item.id !== company.id), company]);
      setError('');
      switchCompany(company);
      return company;
    } catch (error) {
      throw new Error(error.response?.data?.error || 'Could not save company membership');
    }
  };
  const joinCompany = code => saveCompany('/companies/join', { code });
  const createCompany = name => saveCompany('/companies', { name });

  const value = {
    error,
    userCompanies,
    currentCompany,
    switchCompany,
    joinCompany,
    createCompany,
    loading
  };

  return (
    <CompanyContext.Provider value={value}>
      {children}
    </CompanyContext.Provider>
  );
};