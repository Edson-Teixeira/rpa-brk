import React, { useEffect, useState } from 'react';
import { KeyRound, Plus, Power, X } from 'lucide-react';
import { apiFetch, Usuario } from '../lib/api';
import { useAuth } from '../lib/auth';

interface UsersModalProps {
  onClose: () => void;
}

export function UsersModal({ onClose }: UsersModalProps) {
  const { contratosConfig } = useAuth();
  const [usuarios, setUsuarios] = useState<Usuario[]>([]);
  const [loading, setLoading] = useState(true);
  const [msg, setMsg] = useState<{ tipo: 'ok' | 'err'; texto: string } | null>(null);

  const [nome, setNome] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [cargo, setCargo] = useState<'analista' | 'admin'>('analista');
  const [contratos, setContratos] = useState<string[]>(['pavimento_comercial']);

  const carregar = async () => {
    setLoading(true);
    try {
      const data = await apiFetch<{ usuarios: Usuario[] }>('/api/usuarios');
      setUsuarios(data.usuarios || []);
    } catch (e) {
      setMsg({ tipo: 'err', texto: (e as Error).message });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    carregar();
  }, []);

  const toggleNewContrato = (cod: string) => {
    setContratos((prev) => (prev.includes(cod) ? prev.filter((c) => c !== cod) : [...prev, cod]));
  };

  const handleCriar = async (e: React.FormEvent) => {
    e.preventDefault();
    setMsg(null);
    try {
      await apiFetch('/api/usuarios', {
        method: 'POST',
        body: JSON.stringify({ nome, username, password, cargo, contratos }),
      });
      setNome('');
      setUsername('');
      setPassword('');
      setMsg({ tipo: 'ok', texto: 'Usuário criado com sucesso.' });
      carregar();
    } catch (err) {
      setMsg({ tipo: 'err', texto: (err as Error).message });
    }
  };

  const handleToggleUserContrato = async (u: Usuario, cod: string) => {
    const atual = u.contratos || [];
    const prox = atual.includes(cod) ? atual.filter((c) => c !== cod) : [...atual, cod];
    try {
      await apiFetch('/api/usuarios/contratos', {
        method: 'POST',
        body: JSON.stringify({ user_id: u.id, contratos: prox }),
      });
      carregar();
    } catch (err) {
      setMsg({ tipo: 'err', texto: (err as Error).message });
    }
  };

  const handleToggleAtivo = async (u: Usuario) => {
    try {
      await apiFetch('/api/usuarios/toggle', {
        method: 'POST',
        body: JSON.stringify({ user_id: u.id }),
      });
      carregar();
    } catch (err) {
      setMsg({ tipo: 'err', texto: (err as Error).message });
    }
  };

  const handleAlterarCargo = async (u: Usuario, novoCargo: string) => {
    try {
      await apiFetch('/api/usuarios/cargo', {
        method: 'POST',
        body: JSON.stringify({ user_id: u.id, cargo: novoCargo }),
      });
      carregar();
    } catch (err) {
      setMsg({ tipo: 'err', texto: (err as Error).message });
    }
  };

  const handleResetSenha = async (u: Usuario) => {
    const nova = window.prompt(`Nova senha para ${u.username}:`);
    if (!nova) return;
    try {
      await apiFetch('/api/usuarios/senha', {
        method: 'POST',
        body: JSON.stringify({ user_id: u.id, nova_senha: nova }),
      });
      setMsg({ tipo: 'ok', texto: `Senha de ${u.username} atualizada.` });
    } catch (err) {
      setMsg({ tipo: 'err', texto: (err as Error).message });
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: 'rgba(0,0,0,0.55)' }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="erp-card w-full max-w-4xl max-h-[88vh] flex flex-col overflow-hidden">
        <div
          className="px-5 py-3.5 border-b flex items-center justify-between"
          style={{ borderColor: 'var(--border)', background: 'var(--surface-alt)' }}
        >
          <div>
            <h2 className="text-sm font-bold" style={{ color: 'var(--text-strong)' }}>
              Gerenciar Usuários, Cargos & Contratos
            </h2>
            <p className="text-xs" style={{ color: 'var(--muted)' }}>
              Controle de acesso RBAC multi-contrato
            </p>
          </div>
          <button onClick={onClose} className="erp-btn-secondary p-1.5 cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 overflow-y-auto space-y-5">
          {msg && (
            <div
              className="px-3.5 py-2.5 rounded-md text-xs font-medium border"
              style={
                msg.tipo === 'ok'
                  ? { background: 'var(--ok-bg)', color: 'var(--ok)', borderColor: 'var(--ok-border)' }
                  : { background: 'var(--err-bg)', color: 'var(--err)', borderColor: 'var(--err-border)' }
              }
            >
              {msg.texto}
            </div>
          )}

          {/* Form Novo Usuário */}
          <form
            onSubmit={handleCriar}
            className="p-4 rounded-lg border space-y-3"
            style={{ background: 'var(--surface-alt)', borderColor: 'var(--border)' }}
          >
            <div className="text-xs font-bold uppercase tracking-wider" style={{ color: 'var(--muted)' }}>
              Novo Usuário
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2.5 text-xs">
              <input
                required
                placeholder="Nome completo"
                value={nome}
                onChange={(e) => setNome(e.target.value)}
                className="erp-input px-2.5 py-2"
              />
              <input
                required
                placeholder="Login (username)"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                className="erp-input px-2.5 py-2 mono"
              />
              <input
                required
                type="password"
                placeholder="Senha inicial"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="erp-input px-2.5 py-2"
              />
              <select
                value={cargo}
                onChange={(e) => setCargo(e.target.value as 'analista' | 'admin')}
                className="erp-input px-2.5 py-2"
              >
                <option value="analista">Analista</option>
                <option value="admin">Admin</option>
              </select>
              <button type="submit" className="erp-btn-primary px-3 py-2 flex items-center justify-center gap-1.5 cursor-pointer">
                <Plus className="w-3.5 h-3.5" />
                <span>Criar</span>
              </button>
            </div>
            {cargo === 'analista' && (
              <div className="flex flex-wrap items-center gap-3 text-xs pt-1">
                <span style={{ color: 'var(--muted)' }}>Contratos liberados:</span>
                {contratosConfig.map((c) => (
                  <label key={c.codigo} className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={contratos.includes(c.codigo)}
                      onChange={() => toggleNewContrato(c.codigo)}
                    />
                    <span>{c.nome_curto}</span>
                  </label>
                ))}
              </div>
            )}
          </form>

          {/* Lista de Usuários */}
          <div className="border rounded-lg overflow-x-auto" style={{ borderColor: 'var(--border)' }}>
            <table className="w-full text-left border-collapse text-xs erp-table">
              <thead>
                <tr>
                  <th className="py-2.5 px-3">Usuário</th>
                  <th className="py-2.5 px-3">Cargo</th>
                  <th className="py-2.5 px-3">Contratos</th>
                  <th className="py-2.5 px-3">Status</th>
                  <th className="py-2.5 px-3 text-right">Ações</th>
                </tr>
              </thead>
              <tbody>
                {loading ? (
                  <tr>
                    <td colSpan={5} className="py-6 text-center" style={{ color: 'var(--muted)' }}>
                      Carregando usuários...
                    </td>
                  </tr>
                ) : (
                  usuarios.map((u) => (
                    <tr key={u.id}>
                      <td className="py-2.5 px-3">
                        <div className="font-semibold" style={{ color: 'var(--text-strong)' }}>
                          {u.nome}
                        </div>
                        <div className="mono text-[11px]" style={{ color: 'var(--muted)' }}>
                          @{u.username}
                        </div>
                      </td>
                      <td className="py-2.5 px-3">
                        <select
                          value={u.cargo}
                          onChange={(e) => handleAlterarCargo(u, e.target.value)}
                          className="erp-input px-2 py-1 text-xs"
                        >
                          <option value="admin">Admin</option>
                          <option value="analista">Analista</option>
                        </select>
                      </td>
                      <td className="py-2.5 px-3">
                        {u.cargo === 'admin' ? (
                          <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
                            Acesso irrestrito (todos)
                          </span>
                        ) : (
                          <div className="flex flex-wrap gap-1.5">
                            {contratosConfig.map((c) => {
                              const on = (u.contratos || []).includes(c.codigo);
                              return (
                                <button
                                  key={c.codigo}
                                  type="button"
                                  onClick={() => handleToggleUserContrato(u, c.codigo)}
                                  className="px-2 py-0.5 rounded text-[11px] font-medium border cursor-pointer"
                                  style={
                                    on
                                      ? {
                                          background: 'var(--accent-soft)',
                                          color: 'var(--accent-soft-text)',
                                          borderColor: 'var(--accent-soft-border)',
                                        }
                                      : {
                                          background: 'var(--surface-alt)',
                                          color: 'var(--muted)',
                                          borderColor: 'var(--border)',
                                        }
                                  }
                                >
                                  {c.nome_curto}
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </td>
                      <td className="py-2.5 px-3">
                        <span
                          className="px-2 py-0.5 rounded text-[11px] font-semibold"
                          style={
                            u.ativo
                              ? { background: 'var(--ok-bg)', color: 'var(--ok)' }
                              : { background: 'var(--err-bg)', color: 'var(--err)' }
                          }
                        >
                          {u.ativo ? 'Ativo' : 'Inativo'}
                        </span>
                      </td>
                      <td className="py-2.5 px-3 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            onClick={() => handleResetSenha(u)}
                            title="Alterar senha"
                            className="erp-btn-secondary p-1.5 cursor-pointer"
                          >
                            <KeyRound className="w-3.5 h-3.5" />
                          </button>
                          <button
                            onClick={() => handleToggleAtivo(u)}
                            title={u.ativo ? 'Desativar' : 'Reativar'}
                            className="erp-btn-secondary p-1.5 cursor-pointer"
                          >
                            <Power className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}
