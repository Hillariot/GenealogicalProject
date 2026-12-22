import {
  Link,
  NavLink,
  Navigate,
  Outlet,
  Route,
  Routes,
  useParams,
  useLocation,
} from 'react-router-dom';
import { BrandIcon } from './components/BrandIcon';
import { AuthProvider, useAuth } from './auth/AuthProvider';
import { Relationships, RelationshipDetail, MentionPage } from './pages/Relationships';
import { MatchPage } from './pages/Match';
import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { Icon } from './components/Icon';
const TreePage = lazy(() =>
  import('./pages/Tree').then((module) => ({ default: module.TreePage })),
);
const OpenListPage = lazy(() =>
  import('./pages/OpenList').then((module) => ({ default: module.OpenListPage })),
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

function ArchiveNavigation({ onNavigate }: { onNavigate?: () => void }) {
  const { user } = useAuth();
  const { pathname } = useLocation();
  return (
    <nav aria-label="Основная навигация" onClick={onNavigate}>
      <NavLink to="/documents" end>
        <Icon name="documents" /> <span>Документы</span>
      </NavLink>
      <NavLink to="/search">
        <Icon name="search" /> <span>Поиск по документам</span>
      </NavLink>
      <NavLink to="/persons" end={pathname === '/persons/openlist'}>
        <Icon name="persons" /> <span>Каталог персон</span>
      </NavLink>
      {user?.role === 'researcher' && (
        <NavLink to="/persons/openlist">
          <Icon name="search" /> <span>Открытый список</span>
        </NavLink>
      )}
      <NavLink to="/relationships">
        <Icon name="relationships" /> <span>Родственные связи</span>
      </NavLink>
      <NavLink to="/tree">
        <Icon name="tree" /> <span>Генеалогическое дерево</span>
      </NavLink>
      {user?.role === 'researcher' && (
        <NavLink to="/documents/new">
          <Icon name="upload" /> <span>Загрузить документ</span>
        </NavLink>
      )}
    </nav>
  );
}
function Layout() {
  const { user, notice, logout } = useAuth();
  const guard = useDraftGuard();
  const location = useLocation();
  const [menuOpen, setMenuOpen] = useState(false);
  const menu = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!menuOpen) return;
    const dialog = menu.current!;
    dialog.showModal();
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const desktop = window.matchMedia?.('(min-width: 701px)');
    const resize = () => {
      if (desktop?.matches) setMenuOpen(false);
    };
    desktop?.addEventListener('change', resize);
    return () => {
      dialog.close();
      document.body.style.overflow = previousOverflow;
      desktop?.removeEventListener('change', resize);
      trigger.current?.focus();
    };
  }, [menuOpen]);
  if (!user) return <Navigate to="/login" replace />;
  const fullWidthForm = ['/search', '/documents/new'].includes(location.pathname);
  return (
    <div className="app-shell">
      <a className="skip-link" href="#content">
        К содержимому
      </a>
      <aside className="sidebar">
        <Link className="brand desktop-brand" to="/documents">
          <BrandIcon /> ИСТОКИ
        </Link>
        <button
          ref={trigger}
          className="menu-toggle"
          type="button"
          aria-label="Открыть меню"
          aria-expanded={menuOpen}
          aria-controls="mobile-navigation"
          aria-haspopup="dialog"
          onClick={() => setMenuOpen(true)}
        >
          <Icon name="menu" />
        </button>
        <div className="desktop-navigation">
          <ArchiveNavigation />
        </div>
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
            <small>{user.role === 'researcher' ? 'Исследователь' : 'Просмотр'}</small>
          </div>
          <button
            aria-label="Выйти"
            title="Выйти"
            onClick={() => guard.request(() => void logout())}
          >
            <Icon name="logout" />
          </button>
        </div>
        <dialog
          id="mobile-navigation"
          ref={menu}
          className="mobile-menu"
          aria-label="Меню навигации"
          onCancel={() => setMenuOpen(false)}
          onClick={(event) => {
            if (event.target === event.currentTarget) setMenuOpen(false);
          }}
        >
          <div className="mobile-menu-header">
            <BrandIcon />
            <button
              type="button"
              aria-label="Закрыть меню"
              autoFocus
              onClick={() => setMenuOpen(false)}
            >
              <Icon name="close" />
            </button>
          </div>
          <Link className="brand" to="/documents" onClick={() => setMenuOpen(false)}>
            ИСТОКИ
          </Link>
          <ArchiveNavigation onNavigate={() => setMenuOpen(false)} />
        </dialog>
      </aside>
      <div className="main-column">
        <main
          id="content"
          tabIndex={-1}
          className={'main-content' + (fullWidthForm ? ' form-page' : '')}
        >
          {notice && (
            <p className="notice" role="alert">
              {notice}
            </p>
          )}
          <Outlet key={user.id + ':' + user.role} />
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
  const { user } = useAuth();
  const openList = user?.role === 'researcher';
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<Layout />}>
        <Route path="/search" element={<ArchiveSearch />} />
        <Route path="/documents/:id/source" element={<ArchiveSource />} />
        <Route path="/persons" element={<Persons canUpload={user?.role === 'researcher'} />} />
        <Route path="/persons/search" element={<PersonSearch openList={openList} />} />
        <Route
          path="/persons/openlist"
          element={
            <Suspense fallback={<p role="status">Загружаем «Открытый список»…</p>}>
              <OpenListPage />
            </Suspense>
          }
        />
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
        <Route path="/mentions/:id" element={<MentionPage openList={openList} />} />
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
