// ============================================================================
// GLOBAL KAPAK MOBİLYA — CANLI CLERK ORGANIZATION, KOLTUK & RBAC YÖNETİM MERKEZİ
// Hem Clerk Native Organizasyon Rolleri (org:admin, org:factory, org:sales,
// org:social_media, org:viewer) hem eşlenik publicMetadata.department ile çalışır.
// ============================================================================

const DEPT_OPTIONS = [
  { id: 'admin', roleKey: 'org:admin', label: 'Sistem & Kurum Yöneticisi (org:admin)' },
  { id: 'factory', roleKey: 'org:factory', label: 'Fabrika & Üretim MRP (org:factory)' },
  { id: 'sales', roleKey: 'org:sales', label: 'CRM, Satış & Teklif (org:sales)' },
  { id: 'social_media', roleKey: 'org:social_media', label: 'Sosyal Medya & İçerik (org:social_media)' },
  { id: 'viewer', roleKey: 'org:viewer', label: 'Salt Okunur Denetçi (org:viewer)' }
];

function escHtml(v) {
  return String(v ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatTs(ts) {
  if (!ts) return 'Henüz giriş yok';
  try {
    return new Date(Number(ts)).toLocaleString('tr-TR', {
      day: '2-digit',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit'
    });
  } catch (_) {
    return '—';
  }
}

function notify(msg, isError = false) {
  if (typeof window.showToast === 'function') {
    window.showToast(isError ? `⚠️ ${msg}` : msg);
  }
}

function departmentPill(deptId, orgRole) {
  const colorMap = {
    admin: 'background:rgba(245,158,11,0.16);border:1px solid rgba(245,158,11,0.4);color:#fcd34d;',
    factory: 'background:rgba(56,189,248,0.16);border:1px solid rgba(56,189,248,0.38);color:#7dd3fc;',
    sales: 'background:rgba(16,185,129,0.16);border:1px solid rgba(16,185,129,0.38);color:#6ee7b7;',
    social_media: 'background:rgba(168,85,247,0.16);border:1px solid rgba(168,85,247,0.38);color:#d8b4fe;',
    viewer: 'background:rgba(148,163,184,0.16);border:1px solid rgba(148,163,184,0.36);color:#cbd5e1;'
  };
  const style = colorMap[deptId] || colorMap.viewer;
  return `<span style="display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:11.5px;font-weight:700;${style}">${escHtml(orgRole || deptId)}</span>`;
}

export function renderPermissionsModule(data, currentRole) {
  const departments = [
    {
      id: 'admin',
      name: 'Sistem & Kurum Yöneticisi',
      badge: 'org:admin',
      desc: 'Tüm ERP modüllerine, Clerk koltuk/yetki yönetimine, altyapı ayarlarına ve sosyal medya botlarına tam erişim.',
      modules: 'Tüm 9 Modül + Yetki Yönetimi (Tam Yetki)'
    },
    {
      id: 'factory',
      name: 'Fabrika & Üretim Planlama',
      badge: 'org:factory',
      desc: 'MRP üretim iş emirleri, stok/katalog yönetimi, 3D çizim stüdyosu ve katalog fabrikası modüllerine erişim.',
      modules: 'Modül 4 (MRP), Modül 7 (Stok), Modül 8 (Stüdyo), Modül 9 (Katalog)'
    },
    {
      id: 'sales',
      name: 'CRM, Satış & Teklif',
      badge: 'org:sales',
      desc: 'CRM müşterileri, B2C vitrinden gelen teklif talepleri, fiyatlandırma ve ürün kataloğu erişimi.',
      modules: 'Modül 3 (CRM & Teklifler), Modül 7 (Ürün & Sipariş)'
    },
    {
      id: 'social_media',
      name: 'Sosyal Medya & İçerik',
      badge: 'org:social_media',
      desc: '4 sosyal medya botu, kurumsal web sitesi CMS yönetimi ve medya/sunum kütüphanesi modüllerine erişim.',
      modules: 'Modül 1 (Web CMS), Modül 2 (4 Bot), Modül 8 (Stüdyo), Modül 9 (Katalog)'
    },
    {
      id: 'viewer',
      name: 'Salt Okunur Denetçi',
      badge: 'org:viewer',
      desc: 'Tüm panellere ve raporlara salt okunur (Read-Only) erişim; hiçbir oluşturma, düzenleme veya silme yapamaz.',
      modules: 'Tüm 9 Modül (Sadece Görüntüleme — GET)'
    }
  ];

  const modules = [
    { name: '1. Web Sitesi Yönetimi (CMS)', admin: 'Tam Yetki', factory: 'Erişim Yok', sales: 'Erişim Yok', social: 'Yazma & Yönetim', viewer: 'Salt Okunur' },
    { name: '2. Sosyal Medya Botları (4 Bot)', admin: 'Tam Yetki', factory: 'Erişim Yok', sales: 'Erişim Yok', social: 'Yazma & Yönetim', viewer: 'Salt Okunur' },
    { name: '3. CRM, Müşteriler & Teklifler', admin: 'Tam Yetki', factory: 'Erişim Yok', sales: 'Yazma & Yönetim', social: 'Erişim Yok', viewer: 'Salt Okunur' },
    { name: '4. MRP, Üretim Emirleri & Fabrika', admin: 'Tam Yetki', factory: 'Yazma & Yönetim', sales: 'Erişim Yok', social: 'Erişim Yok', viewer: 'Salt Okunur' },
    { name: '5. Altyapı & Sistem Sağlığı', admin: 'Tam Yetki', factory: 'Erişim Yok', sales: 'Erişim Yok', social: 'Erişim Yok', viewer: 'Salt Okunur' },
    { name: '6. Analitik & İstatistikler', admin: 'Tam Yetki', factory: 'Erişim Yok', sales: 'Erişim Yok', social: 'Erişim Yok', viewer: 'Salt Okunur' },
    { name: '7. Ürün, Stok & Katalog Yönetimi', admin: 'Tam Yetki', factory: 'Stok & Teknik', sales: 'Teklif & Sipariş', social: 'Erişim Yok', viewer: 'Salt Okunur' },
    { name: '8. 3D Teknik Çizim & Sunum Stüdyosu', admin: 'Tam Yetki', factory: '3D & Teknik Çizim', sales: 'Erişim Yok', social: 'Medya & Sunum', viewer: 'Salt Okunur' },
    { name: '9. Katalog Görsel Fabrikası', admin: 'Tam Yetki', factory: 'Katalog Üretimi', sales: 'Erişim Yok', social: 'Medya & Sunum', viewer: 'Salt Okunur' }
  ];

  const badgeHtml = val => {
    if (['Tam Yetki', 'Yazma & Yönetim', 'Stok & Teknik', 'Teklif & Sipariş', '3D & Teknik Çizim', 'Medya & Sunum', 'Katalog Üretimi'].includes(val)) {
      return `<span class="badge badge-success">${val}</span>`;
    }
    if (val === 'Salt Okunur') {
      return `<span class="badge badge-primary">👁️ ${val}</span>`;
    }
    return `<span class="badge badge-secondary">🔒 ${val}</span>`;
  };

  let lastSnapshot = null;

  function renderSnapshot(snap) {
    lastSnapshot = snap;
    const kpiBox = document.getElementById('clerk-org-kpis');
    const membersBox = document.getElementById('clerk-org-members-body');
    const invitesBox = document.getElementById('clerk-org-invites-body');
    const syncBadge = document.getElementById('clerk-rbac-sync-status');
    const seatInput = document.getElementById('clerk-seat-limit-input');

    const org = snap?.organization || {};
    const members = Array.isArray(snap?.members) ? snap.members : [];
    const invites = Array.isArray(snap?.invitations) ? snap.invitations : [];
    const maxSeats = Number(org.max_allowed_memberships ?? 20);
    const usedSeats = Number(org.members_count ?? members.length);
    const pct = maxSeats > 0 ? Math.min(100, Math.round((usedSeats / maxSeats) * 100)) : 0;
    const customReady = Boolean(snap?.rbac?.custom_roles_ready);

    if (seatInput && document.activeElement !== seatInput) {
      seatInput.value = String(maxSeats);
    }

    if (syncBadge) {
      syncBadge.innerHTML = customReady
        ? `<span class="badge badge-success">✅ Clerk Özel Rolleri Aktif (org:factory, org:sales, org:social_media, org:viewer)</span>`
        : `<span class="badge badge-primary">⚡ Hazır Değil — "Rolleri & Koltuğu Eşitle" Butonuna Basın</span>`;
    }

    if (kpiBox) {
      kpiBox.innerHTML = `
        <div class="card" style="padding:18px;border:1px solid rgba(56,189,248,0.28);background:#111B2E;">
          <div style="font-size:11px;font-weight:800;color:#94A3B8;text-transform:uppercase;">Koltuk Kapasitesi</div>
          <div style="font-size:26px;font-weight:900;color:#38BDF8;margin-top:4px;">${usedSeats} <span style="font-size:14px;color:#94A3B8;">/ ${maxSeats} Üye</span></div>
          <div style="height:6px;background:rgba(148,163,184,0.2);border-radius:999px;margin-top:8px;overflow:hidden;">
            <div style="height:100%;width:${pct}%;background:linear-gradient(90deg,#38BDF8,#34D399);"></div>
          </div>
          <div style="font-size:11.5px;color:#CBD5E1;margin-top:6px;">${Math.max(0, maxSeats - usedSeats)} boş personel koltuğu mevcut</div>
        </div>
        <div class="card" style="padding:18px;border:1px solid rgba(16,185,129,0.28);background:#111B2E;">
          <div style="font-size:11px;font-weight:800;color:#94A3B8;text-transform:uppercase;">Aktif Personel</div>
          <div style="font-size:26px;font-weight:900;color:#34D399;margin-top:4px;">${members.length} <span style="font-size:13px;color:#A7F3D0;">Hesap</span></div>
          <div style="font-size:12px;color:#CBD5E1;margin-top:8px;">Kurum: <strong>${escHtml(org.name || 'Global Kapak Mobilya')}</strong></div>
        </div>
        <div class="card" style="padding:18px;border:1px solid rgba(245,158,11,0.28);background:#111B2E;">
          <div style="font-size:11px;font-weight:800;color:#94A3B8;text-transform:uppercase;">Bekleyen Davetiyeler</div>
          <div style="font-size:26px;font-weight:900;color:#FBBF24;margin-top:4px;">${invites.length} <span style="font-size:13px;color:#FDE68A;">Davet</span></div>
          <div style="font-size:12px;color:#CBD5E1;margin-top:8px;">B2C Müşteri Ayrımı: <strong>Aktif (Membership Optional)</strong></div>
        </div>
        <div class="card" style="padding:18px;border:1px solid rgba(168,85,247,0.28);background:#111B2E;">
          <div style="font-size:11px;font-weight:800;color:#94A3B8;text-transform:uppercase;">Yetki Mimarisi</div>
          <div style="font-size:17px;font-weight:800;color:#C084FC;margin-top:8px;">${customReady ? 'Clerk Native RBAC + Metadata' : 'Hibrit Geçiş Hazır'}</div>
          <div style="font-size:12px;color:#CBD5E1;margin-top:8px;">Webhook: <code>/api/webhooks/clerk</code></div>
        </div>
      `;
    }

    if (membersBox) {
      if (!members.length) {
        membersBox.innerHTML = '<tr><td colspan="6" style="text-align:center;color:#94a3b8;padding:20px;">Organizasyonda kayıtlı üye bulunamadı.</td></tr>';
      } else {
        membersBox.innerHTML = members.map(m => `
          <tr>
            <td>
              <div style="display:flex;align-items:center;gap:10px;">
                <img src="${escHtml(m.avatar_url)}" alt="" style="width:32px;height:32px;border-radius:50%;object-fit:cover;background:#1e293b;" onerror="this.style.display='none'">
                <div>
                  <strong style="color:#f8fafc;display:block;">${escHtml(m.full_name || m.username)}</strong>
                  <span style="font-size:11.5px;color:#94a3b8;">@${escHtml(m.username || 'kullanici')} • ${escHtml(m.email || 'E-posta tanımlı değil')}</span>
                </div>
              </div>
            </td>
            <td>${departmentPill(m.department, m.org_role)}</td>
            <td style="font-size:12px;color:#cbd5e1;">
              <code>${escHtml(m.department)}</code>
              ${m.metadata_department && m.metadata_department !== m.department ? `<div style="font-size:11px;color:#fbbf24;">metadata: ${escHtml(m.metadata_department)}</div>` : ''}
            </td>
            <td style="font-size:12px;color:#94a3b8;">${formatTs(m.last_sign_in_at)}</td>
            <td>
              <div style="display:flex;gap:6px;align-items:center;">
                <select id="role-select-${escHtml(m.user_id)}" style="background:#0f172a;color:#f8fafc;border:1px solid rgba(148,163,184,0.3);border-radius:8px;padding:6px 8px;font-size:12px;">
                  ${DEPT_OPTIONS.map(opt => `<option value="${opt.id}" ${opt.id === m.department ? 'selected' : ''}>${escHtml(opt.label)}</option>`).join('')}
                </select>
                <button type="button" class="btn-primary" style="padding:6px 10px;font-size:11.5px;" onclick="window.updateClerkMemberRole('${escHtml(m.user_id)}')">Kaydet</button>
              </div>
            </td>
            <td>
              <button type="button" class="btn-secondary" style="padding:6px 10px;font-size:11.5px;border-color:rgba(248,113,113,0.4);color:#fca5a5;" onclick="window.removeClerkMember('${escHtml(m.user_id)}', '${escHtml(m.full_name || m.username)}')">Çıkar</button>
            </td>
          </tr>
        `).join('');
      }
    }

    if (invitesBox) {
      if (!invites.length) {
        invitesBox.innerHTML = '<tr><td colspan="4" style="text-align:center;color:#94a3b8;padding:16px;">Bekleyen e-posta daveti bulunmuyor.</td></tr>';
      } else {
        invitesBox.innerHTML = invites.map(inv => `
          <tr>
            <td><strong style="color:#f8fafc;">${escHtml(inv.email_address)}</strong></td>
            <td>${departmentPill(inv.department, inv.role)}</td>
            <td style="font-size:12px;color:#94a3b8;">${formatTs(inv.created_at)}</td>
            <td>
              <button type="button" class="btn-secondary" style="padding:5px 10px;font-size:11.5px;color:#fca5a5;" onclick="window.revokeClerkInvitation('${escHtml(inv.id)}')">İptal Et</button>
            </td>
          </tr>
        `).join('');
      }
    }
  }

  window.loadClerkOrgPanel = async function (showNotice = false) {
    const membersBox = document.getElementById('clerk-org-members-body');
    if (membersBox && !lastSnapshot) {
      membersBox.innerHTML = '<tr><td colspan="6" style="text-align:center;color:#94a3b8;padding:20px;">📡 Clerk organizasyon üyeleri ve koltuk kapasitesi yükleniyor…</td></tr>';
    }
    try {
      const res = await fetch('/api/clerk-org', { method: 'GET', cache: 'no-store' });
      const json = await res.json().catch(() => null);
      if (!res.ok || !json?.ok) {
        throw new Error(json?.error || `HTTP ${res.status}`);
      }
      renderSnapshot(json);
      if (showNotice) notify('Clerk organizasyon verileri güncellendi.');
    } catch (err) {
      if (membersBox) {
        membersBox.innerHTML = `<tr><td colspan="6" style="text-align:center;color:#fca5a5;padding:20px;">⚠️ Clerk verileri alınamadı: ${escHtml(err.message)}</td></tr>`;
      }
    }
  };

  window.bootstrapClerkRbac = async function (btn) {
    const orig = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '⏳ Clerk Rolleri Eşitleniyor...'; }
    try {
      const seatInput = document.getElementById('clerk-seat-limit-input');
      const seatVal = Number(seatInput?.value || 20) || 20;
      const res = await fetch('/api/clerk-org?op=bootstrap-rbac', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ max_allowed_memberships: seatVal })
      });
      const json = await res.json().catch(() => null);
      if (!res.ok || !json?.ok) throw new Error(json?.error || 'Eşitleme başarısız.');
      renderSnapshot(json);
      notify(`✅ Clerk Native Roller, İzinler ve ${json.sync?.syncedMembers || 0} üye senkronize edildi.`);
    } catch (err) {
      notify(err.message, true);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = orig; }
    }
  };

  window.updateClerkSeatLimit = async function (btn) {
    const seatInput = document.getElementById('clerk-seat-limit-input');
    const nextVal = Number(seatInput?.value || 20);
    if (btn) btn.disabled = true;
    try {
      const res = await fetch('/api/clerk-org?op=update-seat-limit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ max_allowed_memberships: nextVal })
      });
      const json = await res.json().catch(() => null);
      if (!res.ok || !json?.ok) throw new Error(json?.error || 'Koltuk limiti güncellenemedi.');
      renderSnapshot(json);
      notify(json.message || 'Koltuk limiti güncellendi.');
    } catch (err) {
      notify(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  };

  window.toggleClerkAddMode = function (mode) {
    const directFields = document.getElementById('clerk-direct-fields');
    const inviteNote = document.getElementById('clerk-invite-note');
    const modeInput = document.getElementById('clerk-add-mode');
    const tabDirect = document.getElementById('clerk-tab-direct');
    const tabInvite = document.getElementById('clerk-tab-invite');
    if (modeInput) modeInput.value = mode;
    if (directFields) directFields.style.display = mode === 'direct' ? 'grid' : 'none';
    if (inviteNote) inviteNote.style.display = mode === 'invite' ? 'block' : 'none';
    if (tabDirect) tabDirect.style.opacity = mode === 'direct' ? '1' : '0.6';
    if (tabInvite) tabInvite.style.opacity = mode === 'invite' ? '1' : '0.6';
  };

  window.submitClerkMemberForm = async function (ev) {
    ev.preventDefault();
    const btn = document.getElementById('clerk-add-submit-btn');
    const mode = document.getElementById('clerk-add-mode')?.value || 'direct';
    const payload = {
      mode,
      department: document.getElementById('clerk-new-dept')?.value || 'sales',
      email: document.getElementById('clerk-new-email')?.value?.trim() || '',
      first_name: document.getElementById('clerk-new-first')?.value?.trim() || '',
      last_name: document.getElementById('clerk-new-last')?.value?.trim() || '',
      username: document.getElementById('clerk-new-username')?.value?.trim() || '',
      password: document.getElementById('clerk-new-password')?.value || ''
    };
    if (btn) { btn.disabled = true; btn.textContent = '⏳ İşleniyor...'; }
    try {
      const res = await fetch('/api/clerk-org?op=create-member', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const json = await res.json().catch(() => null);
      if (!res.ok || !json?.ok) throw new Error(json?.error || 'Personel eklenemedi.');
      renderSnapshot(json);
      ev.target.reset();
      window.toggleClerkAddMode(mode);
      notify(json.message || 'Personel eklendi.');
    } catch (err) {
      notify(err.message, true);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = mode === 'invite' ? '✉️ Davetiye Gönder' : '➕ Personel Hesabını Oluştur & Ekle'; }
    }
  };

  window.updateClerkMemberRole = async function (userId) {
    const sel = document.getElementById(`role-select-${userId}`);
    const department = sel?.value || '';
    if (!department) return;
    try {
      const res = await fetch('/api/clerk-org?op=update-member-role', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId, department })
      });
      const json = await res.json().catch(() => null);
      if (!res.ok || !json?.ok) throw new Error(json?.error || 'Yetki güncellenemedi.');
      renderSnapshot(json);
      notify(json.message || 'Personel rolü güncellendi.');
    } catch (err) {
      notify(err.message, true);
    }
  };

  window.removeClerkMember = async function (userId, label) {
    if (!window.confirm(`${label} kullanıcısını Global Kapak Mobilya organizasyonundan çıkarmak istediğinize emin misiniz?\n\nERP erişimi hemen kesilir (Clerk kullanıcı geçmişi korunur).`)) {
      return;
    }
    try {
      const res = await fetch('/api/clerk-org?op=remove-member', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId })
      });
      const json = await res.json().catch(() => null);
      if (!res.ok || !json?.ok) throw new Error(json?.error || 'Üye çıkarılamadı.');
      renderSnapshot(json);
      notify(json.message || 'Üye organizasyondan çıkarıldı.');
    } catch (err) {
      notify(err.message, true);
    }
  };

  window.revokeClerkInvitation = async function (invitationId) {
    try {
      const res = await fetch('/api/clerk-org?op=revoke-invitation', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ invitation_id: invitationId })
      });
      const json = await res.json().catch(() => null);
      if (!res.ok || !json?.ok) throw new Error(json?.error || 'Davetiye iptal edilemedi.');
      renderSnapshot(json);
      notify(json.message || 'Davetiye iptal edildi.');
    } catch (err) {
      notify(err.message, true);
    }
  };

  setTimeout(() => { window.loadClerkOrgPanel(false); }, 50);

  return `
    <div class="page-header">
      <div class="page-title-group">
        <div class="breadcrumbs">
          <span>Platform Yönetimi: Clerk Organizations, Koltuk Kapasitesi &amp; Native RBAC</span>
        </div>
        <h1>Clerk Kurumsal Ekip, Koltuk &amp; Yetki Yönetimi</h1>
        <p class="subtitle">
          Global Kapak Mobilya Clerk Organizasyonu (<code>org_3MQEn3zykDenqO7WuKDpWfKDInY</code>) için canlı koltuk kapasitesi (20 üyeye kadar),
          gerçek Clerk Rolleri (<code>org:admin</code>, <code>org:factory</code>, <code>org:sales</code>, <code>org:social_media</code>, <code>org:viewer</code>)
          ve eşlenik <code>publicMetadata.department</code> yönetimi.
        </p>
      </div>
      <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;">
        <button type="button" class="btn-secondary" onclick="window.loadClerkOrgPanel(true)">↻ Yenile</button>
        <button type="button" class="btn-primary" onclick="window.bootstrapClerkRbac(this)">🔄 Clerk Rollerini &amp; 20 Koltuğu Eşitle</button>
      </div>
    </div>

    <div class="alert-banner info" style="margin-bottom:18px;">
      <div class="alert-icon">🔐</div>
      <div class="alert-content" style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;width:100%;">
        <div>
          <strong>Clerk Production Mimarisi (B2B ERP + B2C Vitrin Ayrımı Aktif):</strong>
          <p style="margin:4px 0 0;">
            Organizasyon koltuk limiti <strong>5 → 20</strong> üyeye yükseltildi ve B2C müşterilerin etkilenmemesi için <em>Membership Optional</em> modu açıldı.
            Artık ortak hesaplar yerine her personel için ayrı Clerk hesabı açıp gerçek Clerk rolü atayabilirsiniz.
          </p>
        </div>
        <div id="clerk-rbac-sync-status"></div>
      </div>
    </div>

    <div id="clerk-org-kpis" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px;margin-bottom:20px;"></div>

    <div style="display:grid;grid-template-columns:minmax(280px,1.25fr) minmax(240px,0.75fr);gap:18px;margin-bottom:22px;align-items:start;">
      <div class="card panel">
        <div class="panel-header" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
          <div class="panel-title-wrap">
            <h3>➕ Yeni Personel Ekle veya Davet Et</h3>
          </div>
          <div style="display:flex;gap:6px;">
            <button type="button" id="clerk-tab-direct" class="btn-primary" style="padding:5px 10px;font-size:12px;" onclick="window.toggleClerkAddMode('direct')">Doğrudan Hesap Aç</button>
            <button type="button" id="clerk-tab-invite" class="btn-secondary" style="padding:5px 10px;font-size:12px;opacity:0.6;" onclick="window.toggleClerkAddMode('invite')">E-posta Daveti Gönder</button>
          </div>
        </div>
        <form onsubmit="window.submitClerkMemberForm(event)" style="padding:16px;display:flex;flex-direction:column;gap:12px;">
          <input type="hidden" id="clerk-add-mode" value="direct">
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
            <div>
              <label style="display:block;font-size:11.5px;color:#94a3b8;margin-bottom:4px;">E-posta Adresi</label>
              <input id="clerk-new-email" type="email" placeholder="personel@globalkapakmobilya.com" style="width:100%;padding:9px 11px;border-radius:8px;border:1px solid rgba(148,163,184,0.28);background:#0f172a;color:#f8fafc;font-size:13px;">
            </div>
            <div>
              <label style="display:block;font-size:11.5px;color:#94a3b8;margin-bottom:4px;">Departman &amp; Clerk Rolü</label>
              <select id="clerk-new-dept" style="width:100%;padding:9px 11px;border-radius:8px;border:1px solid rgba(148,163,184,0.28);background:#0f172a;color:#f8fafc;font-size:13px;">
                ${DEPT_OPTIONS.map(opt => `<option value="${opt.id}">${escHtml(opt.label)}</option>`).join('')}
              </select>
            </div>
          </div>

          <div id="clerk-direct-fields" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;">
            <div>
              <label style="display:block;font-size:11.5px;color:#94a3b8;margin-bottom:4px;">Ad</label>
              <input id="clerk-new-first" type="text" placeholder="Örn. Ahmet" style="width:100%;padding:9px 11px;border-radius:8px;border:1px solid rgba(148,163,184,0.28);background:#0f172a;color:#f8fafc;font-size:13px;">
            </div>
            <div>
              <label style="display:block;font-size:11.5px;color:#94a3b8;margin-bottom:4px;">Soyad</label>
              <input id="clerk-new-last" type="text" placeholder="Örn. Yılmaz" style="width:100%;padding:9px 11px;border-radius:8px;border:1px solid rgba(148,163,184,0.28);background:#0f172a;color:#f8fafc;font-size:13px;">
            </div>
            <div>
              <label style="display:block;font-size:11.5px;color:#94a3b8;margin-bottom:4px;">Kullanıcı Adı</label>
              <input id="clerk-new-username" type="text" placeholder="ahmet_satis" style="width:100%;padding:9px 11px;border-radius:8px;border:1px solid rgba(148,163,184,0.28);background:#0f172a;color:#f8fafc;font-size:13px;">
            </div>
            <div>
              <label style="display:block;font-size:11.5px;color:#94a3b8;margin-bottom:4px;">Giriş Şifresi (min 8 krk)</label>
              <input id="clerk-new-password" type="password" placeholder="Opsiyonel veya şifre" style="width:100%;padding:9px 11px;border-radius:8px;border:1px solid rgba(148,163,184,0.28);background:#0f172a;color:#f8fafc;font-size:13px;">
            </div>
          </div>

          <div id="clerk-invite-note" style="display:none;font-size:12px;color:#94a3b8;background:rgba(56,189,248,0.08);padding:10px 12px;border-radius:8px;border:1px solid rgba(56,189,248,0.22);">
            Clerk tarafından belirtilen e-postaya resmi organizasyon daveti gönderilir. Personel bağlantıyı onayladığında seçilen departman rolüyle otomatik ERP'ye bağlanır.
          </div>

          <div style="display:flex;justify-content:flex-end;">
            <button type="submit" id="clerk-add-submit-btn" class="btn-primary">➕ Personel Hesabını Oluştur &amp; Ekle</button>
          </div>
        </form>
      </div>

      <div class="card panel">
        <div class="panel-header">
          <div class="panel-title-wrap">
            <h3>🪑 Koltuk Kapasitesi Ayarı</h3>
            <span class="tag">max_allowed_memberships</span>
          </div>
        </div>
        <div style="padding:16px;display:flex;flex-direction:column;gap:12px;">
          <p style="font-size:12.5px;color:#94a3b8;line-height:1.55;margin:0;">
            Organizasyondaki maksimum personel koltuğu sayısını yönetin. Mevcut Clerk planı kurum başına <strong>20 üyeye</strong> kadar izin verir (25+ / sınırsız için Clerk Pro gerekir).
          </p>
          <div style="display:flex;gap:8px;align-items:center;">
            <input id="clerk-seat-limit-input" type="number" min="1" max="500" value="20" style="width:100px;padding:9px 11px;border-radius:8px;border:1px solid rgba(148,163,184,0.28);background:#0f172a;color:#f8fafc;font-size:14px;font-weight:700;">
            <button type="button" class="btn-primary" onclick="window.updateClerkSeatLimit(this)">Kapasiteyi Kaydet</button>
          </div>
        </div>
      </div>
    </div>

    <div class="card panel" style="margin-bottom:22px;">
      <div class="panel-header">
        <div class="panel-title-wrap">
          <h3>👥 Canlı Clerk Organizasyon Üyeleri</h3>
          <span class="tag">Global Kapak Mobilya</span>
        </div>
      </div>
      <div class="table-responsive">
        <table class="data-table">
          <thead>
            <tr>
              <th>Personel / Kimlik</th>
              <th>Clerk Org Rolü</th>
              <th>Departman</th>
              <th>Son Giriş</th>
              <th>Rol / Departman Değiştir</th>
              <th>İşlem</th>
            </tr>
          </thead>
          <tbody id="clerk-org-members-body">
            <tr><td colspan="6" style="text-align:center;color:#94a3b8;padding:20px;">Yükleniyor…</td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="card panel" style="margin-bottom:22px;">
      <div class="panel-header">
        <div class="panel-title-wrap">
          <h3>✉️ Bekleyen Clerk Organizasyon Davetleri</h3>
          <span class="tag">Pending Invitations</span>
        </div>
      </div>
      <div class="table-responsive">
        <table class="data-table">
          <thead>
            <tr>
              <th>E-posta Adresi</th>
              <th>Atanan Rol</th>
              <th>Davet Tarihi</th>
              <th>İşlem</th>
            </tr>
          </thead>
          <tbody id="clerk-org-invites-body">
            <tr><td colspan="4" style="text-align:center;color:#94a3b8;padding:16px;">Yükleniyor…</td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="section-title-row">
      <h3>Tanımlı Clerk Departman Rolleri (5 Rol)</h3>
      <span class="tag">Webhook: <code>/api/webhooks/clerk</code> (Svix Aktif)</span>
    </div>

    <div class="channel-grid">
      ${departments.map(d => `
        <div class="card channel-card">
          <div class="channel-header">
            <h4>${d.name}</h4>
            <span class="badge badge-primary">${d.badge}</span>
          </div>
          <p style="font-size: 13px; color: var(--text-muted); margin: 8px 0 12px 0;">${d.desc}</p>
          <div style="font-size: 12px;">
            <span>Yetkili Alanlar:</span>
            <strong style="display:block; margin-top:4px; color:#f8fafc;">${d.modules}</strong>
          </div>
        </div>
      `).join('')}
    </div>

    <div class="card panel" style="margin-top: 24px;">
      <div class="panel-header">
        <div class="panel-title-wrap">
          <h3>Departman × Modül &amp; API Erişim Matrisi</h3>
          <span class="tag">Native Clerk Role + publicMetadata.department</span>
        </div>
      </div>
      <div class="table-responsive">
        <table class="data-table">
          <thead>
            <tr>
              <th>Modül / İşlev Alanı</th>
              <th>org:admin</th>
              <th>org:factory</th>
              <th>org:sales</th>
              <th>org:social_media</th>
              <th>org:viewer</th>
            </tr>
          </thead>
          <tbody>
            ${modules.map(m => `
              <tr>
                <td><strong>${m.name}</strong></td>
                <td>${badgeHtml(m.admin)}</td>
                <td>${badgeHtml(m.factory)}</td>
                <td>${badgeHtml(m.sales)}</td>
                <td>${badgeHtml(m.social)}</td>
                <td>${badgeHtml(m.viewer)}</td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
    </div>
  `;
}
