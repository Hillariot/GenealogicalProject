import { Link, NavLink, Navigate, Outlet, Route, Routes, useParams } from 'react-router-dom';
import { BrandIcon } from './components/BrandIcon';
import { AuthProvider, useAuth } from './auth/AuthProvider';
import { Relationships, RelationshipDetail, MentionPage } from './pages/Relationships';
import { MatchPage } from './pages/Match';
import { lazy, Suspense } from 'react';
const TreePage = lazy(() =>
  import('./pages/Tree').then((module) => ({ default: module.TreePage })),
);
import { Persons } from './pages/Persons';
import { PersonMatches } from './pages/PersonMatches';
import { PersonSearch } from './pages/PersonSearch';
import { ArchiveSearch } from './pages/ArchiveSearch';
import { ArchiveSource } from './pages/ArchiveSource';
import { Catalog } from './pages/Catalog';
import { DocumentPage, NewDocument } from './pages/Document';
import { Login } from './pages/Login';
import { DraftGuardProvider, useDraftGuard } from './navigation/DraftGuard';

function Layout() {
  const { user, notice, logout } = useAuth();
  const guard = useDraftGuard();
  if (!user) return <Navigate to="/login" replace />;
  return (
    <div className="app-shell">
      <a className="skip-link" href="#content">
        К содержимому
      </a>
      <aside className="sidebar">
        <Link className="brand" to="/documents">
          <BrandIcon />
          ИСТОКИ
        </Link>
        <div className="workspace-label">ЛИЧНЫЙ АРХИВ</div>
        <nav aria-label="Основная навигация">
          <NavLink to="/documents" end>
            ▤ <span>Документы</span>
          </NavLink>
          <NavLink to="/search">
            ⌕ <span>Поиск по документам</span>
          </NavLink>
          <NavLink to="/persons">
            ♙ <span>Каталог персон</span>
          </NavLink>
          <NavLink to="/relationships">
            ♧ <span>Родственные связи</span>
          </NavLink>
          <NavLink to="/tree">
            ♧ <span>Генеалогическое дерево</span>
          </NavLink>
          {user.role === 'researcher' && (
            <NavLink to="/documents/new">
              ＋ <span>Загрузить документ</span>
            </NavLink>
          )}
        </nav>
        <div className="sidebar-note">
          <span>✳</span>
          <p>
            Каждая запись —<br />
            часть большой истории.
          </p>
        </div>
        <div className="account">
          <span className="avatar">{user.login[0]?.toUpperCase()}</span>
          <div>
            <strong>{user.login}</strong>
            <small>{user.role === 'researcher' ? 'Исследователь' : 'Наблюдатель'}</small>
          </div>
          <button
            aria-label="Выйти"
            title="Выйти"
            onClick={() => guard.request(() => void logout())}
          >
            ↪
          </button>
        </div>
      </aside>
      <div className="main-column">
        <div className="topbar">
          <span>Рабочее пространство / Личный архив</span>
          <span className="private-label">◈ Личный архив</span>
        </div>
        <main id="content" tabIndex={-1} className="main-content">
          {notice && (
            <p className="notice" role="alert">
              {notice}
            </p>
          )}
          <Outlet />
        </main>
        <footer className="app-footer">
          ИСТОКИ <span>Источники. Свидетельства. История семьи.</span>
        </footer>
      </div>
    </div>
  );
}
function ResearcherRoute() {
  const { user } = useAuth();
  return user?.role === 'researcher' ? (
    <NewDocument />
  ) : (
    <section className="panel detail-panel">
      <h1>Просмотр без загрузки</h1>
      <p>Загрузка доступна только исследователю.</p>
      <Link to="/documents">Вернуться в каталог</Link>
    </section>
  );
}
function PersonEntry() {
  const { id = '' } = useParams();
  return <Navigate to={'/mentions/' + encodeURIComponent(id)} replace />;
}
export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<Layout />}>
        <Route path="/search" element={<ArchiveSearch />} />
        <Route path="/documents/:id/source" element={<ArchiveSource />} />
        <Route path="/persons" element={<Persons />} />
        <Route path="/persons/search" element={<PersonSearch />} />
        <Route path="/persons/:id/matches" element={<PersonMatches />} />
        <Route path="/persons/:id" element={<PersonEntry />} />
        <Route
          path="/tree"
          element={
            <Suspense fallback={<p role="status">Загружаем дерево…</p>}>
              <TreePage />
            </Suspense>
          }
        />
        <Route path="/relationships" element={<Relationships />} />
        <Route path="/relationships/:id" element={<RelationshipDetail />} />
        <Route path="/mentions/:id" element={<MentionPage />} />
        <Route path="/matches/:id" element={<MatchPage />} />
        <Route path="/documents" element={<Catalog />} />
        <Route path="/documents/new" element={<ResearcherRoute />} />
        <Route path="/documents/:id" element={<DocumentPage />} />
        <Route path="*" element={<Navigate to="/documents" replace />} />
      </Route>
    </Routes>
  );
}
export function App() {
  return (
    <AuthProvider>
      <DraftGuardProvider>
        <AppRoutes />
      </DraftGuardProvider>
    </AuthProvider>
  );
}
