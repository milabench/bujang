// Minimal standalone app around @milabench/bujang, served by the default bujang server.
import React from 'react';
import ReactDOM from 'react-dom/client';
import { BujangApp } from '../src';
import '../src/theme.css';

ReactDOM.createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
        <BujangApp />
    </React.StrictMode>,
);
