import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.jsx'
import {
  initNotificationAudio,
  registerNotificationServiceWorker,
} from './utils/notificationSound'

initNotificationAudio()
registerNotificationServiceWorker()

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
