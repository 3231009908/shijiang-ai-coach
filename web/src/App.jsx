import { useEffect } from 'react'
import { Routes, Route, Link, useLocation } from 'react-router-dom'
import Home from './pages/Home.jsx'
import Draw from './pages/Draw.jsx'
import Prep from './pages/Prep.jsx'
import Lecture from './pages/Lecture.jsx'
import Processing from './pages/Processing.jsx'
import Report from './pages/Report.jsx'
import History from './pages/History.jsx'

export default function App() {
  const loc = useLocation()
  useEffect(() => { window.scrollTo(0, 0) }, [loc.pathname])
  return (
    <div className="app">
      <nav className="topnav">
        <Link to="/" className="brand">
          <span className="brand__mark">镜</span>
          <span className="brand__name">试讲镜<small>ShiJiang Coach</small></span>
        </Link>
        <div className="nav-links">
          <Link to="/" className={loc.pathname === '/' ? 'is-on' : ''}>练习台</Link>
          <Link to="/history" className={loc.pathname === '/history' ? 'is-on' : ''}>成长档案</Link>
        </div>
      </nav>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/session/draw" element={<Draw />} />
        <Route path="/session/prep" element={<Prep />} />
        <Route path="/session/lecture" element={<Lecture />} />
        <Route path="/session/processing" element={<Processing />} />
        <Route path="/report/:id" element={<Report />} />
        <Route path="/history" element={<History />} />
      </Routes>
    </div>
  )
}
