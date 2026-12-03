import InstrumentFlag from './InstrumentFlag.jsx'
import { splitInstruments } from '../data/flags.js'

// Running text with an icon before every ticker in it: "Sold 0.08 XAUUSD at 4040".
export default function FlaggedText({ children }) {
  return splitInstruments(children).map((p, i) => (typeof p === 'string'
    ? p
    : <span key={i}><InstrumentFlag symbol={p.symbol} size="sm" className="inst-flags--inline" />{p.text}</span>))
}
