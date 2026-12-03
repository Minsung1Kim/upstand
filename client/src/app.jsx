import React, { lazy, Suspense, useEffect } from 'react';
import { BrowserRouter as Router, Routes, Route, Navigate } from 'react-router-dom';
import { AuthProvider } from './context/AuthContext';
import { TeamProvider, useTeam } from './context/TeamContext';
import { CompanyProvider, useCompany } from './context/CompanyContext';
import { useAuth } from './context/AuthContext';
import webSocketService from './services/websocket';




// Import your components
import Login from './pages/Login';
import Register from './pages/Register';
const Dashboard = lazy(() => import('./pages/Dashboard'));
import TeamSettings from './pages/TeamSettings';
import StandupForm from './pages/StandupForm';
const SprintPlanning = lazy(() => import('./pages/SprintPlanning'));
import Retrospective from './pages/Retrospective';
import PrivateRoute from './components/PrivateRoute';
const SprintManagement = lazy(() => import('./pages/SprintManagement'));
const Analytics = lazy(() => import('./pages/Analytics'));
const BlockerManagement = lazy(() => import('./pages/BlockerManagement'));
import CompanySelector from './components/CompanySelector';
import CreateCompany from './components/CreateCompany';
import JoinCompany from './components/JoinCompany';

// WebSocket Connection Component
function WebSocketManager() {
  const { currentUser } = useAuth();
  const { currentTeam } = useTeam();
  const { currentCompany } = useCompany();
  const teamId = currentTeam?.id;
  const companyId = currentCompany?.id;

  useEffect(() => {
    if (!currentUser || !teamId || !companyId) return;
    webSocketService.connect(teamId, companyId);
    return () => webSocketService.disconnect();
  }, [currentUser, teamId, companyId]);

  return null;
}

function AppContent() {
  return (
    <div className="App">
      <WebSocketManager />
      <Suspense fallback={<p role="status">Loading…</p>}>
      <Routes>
        {/* Public Routes */}
        <Route path="/login" element={<Login />} />
        <Route path="/register" element={<Register />} />
        
        {/* Protected Routes - using PrivateRoute wrapper */}
        <Route element={<PrivateRoute />}>
          <Route path="/company/select" element={<CompanySelector />} />
          <Route path="/company/create" element={<CreateCompany />} />
          <Route path="/company/join" element={<JoinCompany />} />
          <Route path="/" element={<Navigate to="/dashboard" replace />} />
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/teams" element={<TeamSettings />} />
          <Route path="/standup" element={<StandupForm />} />
          <Route path="/sprint-planning" element={<SprintPlanning />} />
          <Route path="/sprint-management" element={<SprintManagement />} />
          <Route path="/retrospectives" element={<Retrospective />} />
          <Route path="/analytics" element={<Analytics />} />
          <Route path="/blockers" element={<BlockerManagement />} />
        </Route>
        
        {/* Catch all route */}
        <Route path="*" element={<Navigate to="/dashboard" replace />} />
      </Routes>
      </Suspense>
    </div>
  );
}

function App() {
  return (
    <AuthProvider>
      <CompanyProvider>
        <TeamProvider>
          <Router>
            <AppContent />
          </Router>
        </TeamProvider>
      </CompanyProvider>
    </AuthProvider>
  );
}

export default App;