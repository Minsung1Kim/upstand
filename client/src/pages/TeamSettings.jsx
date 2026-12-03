import React, { useState, useEffect } from 'react';
import { useTeam } from '../context/TeamContext';
import { useCompany } from '../context/CompanyContext';
import { PlusIcon, UserGroupIcon, ShieldCheckIcon, CodeBracketIcon, CogIcon, EllipsisVerticalIcon, TrashIcon, UserIcon } from '@heroicons/react/24/outline';
import api from '../services/api';

const ROLES = {
  OWNER: { name: 'Owner', icon: ShieldCheckIcon, color: 'text-purple-600', description: 'Full control over team settings and members' },
  MANAGER: { name: 'Manager', icon: CogIcon, color: 'text-blue-600', description: 'Manage sprints, view reports, and moderate standups' },
  DEVELOPER: { name: 'Developer', icon: CodeBracketIcon, color: 'text-green-600', description: 'Submit standups and participate in sprints' },
  VIEWER: { name: 'Viewer', icon: UserGroupIcon, color: 'text-gray-600', description: 'View team activity and reports only' }
};

function TeamSettings() {
  const { teams, currentTeam, setCurrentTeam, refreshTeams } = useTeam();
  const { currentCompany } = useCompany();
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [newTeamName, setNewTeamName] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [availableTeams, setAvailableTeams] = useState([]);
  const [loadingAvailable, setLoadingAvailable] = useState(false);
  const [showDropdown, setShowDropdown] = useState(null);
  const [showMembersModal, setShowMembersModal] = useState(null);

  useEffect(() => {
    let active = true;
    setAvailableTeams([]);
    if (!currentCompany?.id) return;
    setLoadingAvailable(true);
    api.get('/teams/available').then(({ data }) => {
      if (active) setAvailableTeams(data.teams);
    }).catch(error => {
      if (active) setError(error.response?.data?.error || 'Could not load available teams.');
    }).finally(() => {
      if (active) setLoadingAvailable(false);
    });
    return () => { active = false; };
  }, [teams, currentCompany?.id]);

  const handleCreateTeam = async (e) => {
    e.preventDefault();
    if (!newTeamName.trim()) {
      setError('Team name is required');
      return;
    }

    setLoading(true);
    setError('');

    try {
      // Make direct API call to create team
      const response = await api.post('/teams', {
        name: newTeamName.trim(),
        description: ''
      });
      
      if (response.data.success) {
        setNewTeamName('');
        setShowCreateForm(false);
        alert(`Team "${newTeamName}" created successfully! You can now invite members and start managing standups.`);
        
        // Refresh teams
        if (refreshTeams && typeof refreshTeams === 'function') {
          await refreshTeams();
        }
      } else {
        throw new Error(response.data.error || 'Failed to create team');
      }
    } catch (error) {
      console.error('Team creation error:', error);
      setError('Failed to create team: ' + (error.response?.data?.error || error.message));
    } finally {
      setLoading(false);
    }
  };

  const handleJoinTeam = async teamId => {
    try {
      await api.post(`/teams/${teamId}/join`);
      await refreshTeams();
    } catch (error) {
      setError(error.response?.data?.error || 'Could not join team.');
    }
  };

  const handleLeaveTeam = async (teamId, teamName) => {
    if (window.confirm(`Are you sure you want to leave "${teamName}"? You'll lose access to team standups and data.`)) {
      try {
        // Make API call to leave team
        const response = await api.post(`/teams/${teamId}/leave`);
        
        if (response.data.success) {
          
          // Update teams context
          if (refreshTeams && typeof refreshTeams === 'function') {
            await refreshTeams();
          }
          
          // If this was the current team, clear selection
          if (currentTeam?.id === teamId) {
            setCurrentTeam(null);
          }
          
          // Close dropdown and refresh UI
          setShowDropdown(null);
          
          alert(`You have left "${teamName}". You can rejoin later if needed.`);
          
          
        } else {
          throw new Error(response.data.error || 'Failed to leave team');
        }
      } catch (error) {
        console.error('Leave team error:', error);
        alert('Failed to leave team: ' + (error.response?.data?.error || error.message));
      }
    }
  };

  const handleDeleteTeam = async (teamId, teamName) => {
    if (window.confirm(`Delete "${teamName}"? Members will lose access to this team. Its historical records will remain stored.`)) {
      const confirmation = prompt(`To delete "${teamName}", type "DELETE" (all caps):`);
      
      if (confirmation === 'DELETE') {
        try {
          // Make API call to delete team from database
          const response = await api.delete(`/teams/${teamId}`);
          
          if (response.data.success) {
            
            // Update teams context
            if (refreshTeams && typeof refreshTeams === 'function') {
              await refreshTeams();
            }
            
            // If this was the current team, clear selection
            if (currentTeam?.id === teamId) {
              setCurrentTeam(null);
            }
            
            // Close dropdown and refresh UI
            setShowDropdown(null);
            
            alert(`Team "${teamName}" has been permanently deleted.`);
            
            
          } else {
            throw new Error(response.data.error || 'Failed to delete team');
          }
        } catch (error) {
          console.error('Delete team error:', error);
          alert('Failed to delete team: ' + (error.response?.data?.error || error.message));
        }
      } else {
        alert('Team deletion cancelled - confirmation text did not match.');
      }
    }
  };

  const handleShowMembers = async (team) => {
    setShowDropdown(null);
    try {
      const { data } = await api.get(`/teams/${team.id}`);
      setShowMembersModal({ team, members: data.team.members });
    } catch (error) {
      setError(error.response?.data?.error || 'Could not load team members.');
    }
  };

  const isUserAlreadyInTeam = (teamId) => {
    return teams && teams.some(team => team.id === teamId);
  };

  const getRoleIcon = (role) => {
    const roleInfo = ROLES[role?.toUpperCase()] || ROLES.DEVELOPER;
    const IconComponent = roleInfo.icon;
    return <IconComponent className={`w-5 h-5 ${roleInfo.color}`} />;
  };

  const getRoleInfo = (role) => {
    return ROLES[role?.toUpperCase()] || ROLES.DEVELOPER;
  };

  // Show access denied for non-managers

  return (
    <div className="max-w-4xl mx-auto" onClick={() => setShowDropdown(null)}>
      <div className="bg-white rounded-lg shadow p-6">
        <h1 className="text-2xl font-bold mb-6">Team Settings</h1>
        
        {/* Current Company Display */}
        {currentCompany && (
          <div className="mb-6 p-4 bg-blue-50 border border-blue-200 rounded-lg">
            <h3 className="font-semibold text-blue-900">Current Company: {currentCompany.name}</h3>
            <p className="text-sm text-blue-700">Code: {currentCompany.code}</p>
          </div>
        )}
        
        {/* Your Teams Section */}
        <div className="mb-8">
          <h2 className="text-lg font-semibold mb-4">Your Teams</h2>
          {teams && teams.length > 0 ? (
            <div className="space-y-3">
              {teams.map(team => {
                const roleInfo = getRoleInfo(team.role);
                return (
                  <div 
                    key={team.id} 
                    className={`p-4 border rounded-lg cursor-pointer transition-colors ${
                      currentTeam?.id === team.id 
                        ? 'border-blue-500 bg-blue-50' 
                        : 'border-gray-200 hover:bg-gray-50'
                    }`}
                    onClick={() => setCurrentTeam(team)}
                  >
                    <div className="flex items-center justify-between">
                      <div className="flex items-center space-x-3">
                        {getRoleIcon(team.role)}
                        <div>
                          <h3 className="font-semibold">{team.name}</h3>
                          <p className="text-sm text-gray-600">
                            {roleInfo.name} • {team.member_count || 1} members
                          </p>
                        </div>
                      </div>
                      
                      <div className="relative">
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            setShowDropdown(showDropdown === team.id ? null : team.id);
                          }}
                          className="p-1 hover:bg-gray-200 rounded-full"
                        >
                          <EllipsisVerticalIcon className="w-5 h-5 text-gray-500" />
                        </button>
                        
                        {showDropdown === team.id && (
                          <div className="absolute right-0 mt-2 w-48 bg-white border border-gray-200 rounded-md shadow-lg z-10">
                            <div className="py-1">
                              <button
                                onClick={(e) => {
                                  e.stopPropagation();
                                  handleShowMembers(team);
                                }}
                                className="flex items-center px-4 py-2 text-sm text-gray-700 hover:bg-gray-100 w-full text-left"
                              >
                                <UserIcon className="w-4 h-4 mr-2" />
                                View Members
                              </button>
                              
                              <div className="border-t border-gray-100"></div>
                              
                              {team.role !== 'OWNER' ? (
                                <button
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleLeaveTeam(team.id, team.name);
                                  }}
                                  className="flex items-center px-4 py-2 text-sm text-orange-600 hover:bg-orange-50 w-full text-left"
                                >
                                  <TrashIcon className="w-4 h-4 mr-2" />
                                  Leave Team
                                </button>
                              ) : (
                                <button
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleDeleteTeam(team.id, team.name);
                                  }}
                                  className="flex items-center px-4 py-2 text-sm text-red-600 hover:bg-red-50 w-full text-left"
                                >
                                  <TrashIcon className="w-4 h-4 mr-2" />
                                  Delete Team
                                </button>
                              )}
                            </div>
                          </div>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="text-center py-8 text-gray-500">
              <UserGroupIcon className="w-12 h-12 mx-auto mb-4 text-gray-300" />
              <p className="mb-4">You haven't joined any teams yet.</p>
              <button
                onClick={() => setShowCreateForm(true)}
                className="bg-blue-600 text-white px-4 py-2 rounded-md hover:bg-blue-700 transition-colors"
              >
                Create Your First Team
              </button>
            </div>
          )}
        </div>

        {/* Create Team Section */}
        <div className="mb-8">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-lg font-semibold">Create New Team</h2>
          </div>
          
          {!showCreateForm ? (
            <button
              onClick={() => setShowCreateForm(true)}
              className="flex items-center px-4 py-2 text-green-600 border border-green-600 rounded-md hover:bg-green-50 transition-colors"
            >
              <PlusIcon className="w-5 h-5 mr-2" />
              Create Team
            </button>
          ) : (
            <form onSubmit={handleCreateTeam} className="space-y-4 p-4 border rounded-lg bg-gray-50">
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-2">
                  Team Name
                </label>
                <input
                  type="text"
                  value={newTeamName}
                  onChange={(e) => setNewTeamName(e.target.value)}
                  className="w-full px-3 py-2 border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-blue-500"
                  placeholder="e.g., Frontend Team, Backend Squad, QA Team"
                  maxLength={50}
                />
              </div>
              
              {error && (
                <div className="text-red-600 text-sm">{error}</div>
              )}
              
              <div className="flex space-x-3">
                <button
                  type="submit"
                  disabled={loading}
                  className="bg-blue-600 text-white px-4 py-2 rounded-md hover:bg-blue-700 disabled:opacity-50 transition-colors"
                >
                  {loading ? 'Creating...' : 'Create Team'}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setShowCreateForm(false);
                    setNewTeamName('');
                    setError('');
                  }}
                  className="px-4 py-2 text-gray-600 border border-gray-300 rounded-md hover:bg-gray-50 transition-colors"
                >
                  Cancel
                </button>
              </div>
            </form>
          )}
        </div>

        {/* Available Teams Section */}
        <div className="mb-8">
          <h2 className="text-lg font-semibold mb-4">Available Teams to Join</h2>
          {loadingAvailable ? (
            <div className="text-center py-4">
              <div className="animate-spin rounded-full h-6 w-6 border-b-2 border-blue-600 mx-auto"></div>
              <p className="text-sm text-gray-600 mt-2">Loading available teams...</p>
            </div>
          ) : availableTeams && availableTeams.length > 0 ? (
            <div className="space-y-3">
              {availableTeams
                .filter(team => !isUserAlreadyInTeam(team.id))
                .map(team => (
                <div key={team.id} className="p-4 border border-gray-200 rounded-lg hover:bg-gray-50">
                  <div className="flex items-center justify-between">
                    <div>
                      <h3 className="font-semibold">{team.name}</h3>
                      <p className="text-sm text-gray-600">
                        {team.member_count} members
                      </p>
                    </div>
                    <button
                      onClick={() => handleJoinTeam(team.id, team.name)}
                      className="bg-green-600 text-white px-4 py-2 rounded-md hover:bg-green-700 transition-colors text-sm"
                    >
                      Join Team
                    </button>
                  </div>
                </div>
              ))}
              
              {availableTeams.filter(team => !isUserAlreadyInTeam(team.id)).length === 0 && (
                <div className="text-center py-8 text-gray-500">
                  <p>No available teams to join.</p>
                  <p className="text-sm mt-2">Create a new team or ask your manager to invite you to an existing team.</p>
                </div>
              )}
            </div>
          ) : (
            <div className="text-center py-8 text-gray-500">
              <p>No teams available at the moment.</p>
            </div>
          )}
        </div>
      </div>

      {/* Members Modal */}
      {showMembersModal && (
        <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50">
          <div className="bg-white rounded-lg p-6 w-96 max-w-90vw">
            <h3 className="text-lg font-semibold mb-4">Members of {showMembersModal.team.name}</h3>
            <div className="space-y-3 max-h-64 overflow-y-auto">
              {showMembersModal.members.map(member => {
                const roleInfo = getRoleInfo(member.role);
                const IconComponent = roleInfo.icon;
                return (
                  <div key={member.id} className="flex items-center space-x-3 p-2 border rounded">
                    <IconComponent className={`w-4 h-4 ${roleInfo.color}`} />
                    <div className="flex-1">
                      <div className="font-medium">{member.display_name || member.email}</div>
                      <div className="text-sm text-gray-600">{member.email}</div>
                    </div>
                    <span className={`text-xs px-2 py-1 rounded ${roleInfo.color} bg-gray-100`}>
                      {roleInfo.name}
                    </span>
                  </div>
                );
              })}
            </div>
            <div className="flex justify-end mt-4">
              <button
                onClick={() => setShowMembersModal(null)}
                className="px-4 py-2 bg-blue-600 text-white rounded-md hover:bg-blue-700"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default TeamSettings;