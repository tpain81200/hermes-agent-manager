// The Live page (main navigation): pick an agent and talk.
import { renderLive, leave as leaveHome } from './home.js';

export const hasList = false;
export const hasDetail = () => true;
export function renderList() { }
export const leave = leaveHome;
export const renderMain = renderLive;
